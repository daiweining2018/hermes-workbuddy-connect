"""DSML tool-call recovery: when the model writes its call into the text.

The WorkBuddy upstream sometimes emits the tool call into `delta.content`
instead of `delta.tool_calls`. The user then sees markup in the reply and the
agent waits forever for a tool result that was never requested.

The scanner, the ignored-region handling (markdown fences, code spans, CDATA,
comments), the parameter parser and the streaming buffer are ported from
`src/codebuddy_proxy/dsml_parser.py` in workbuddy2api (MIT, Copyright (c) 2026
Mayer) — the same upstream, so the same edge cases. The four gates below are
from dsh-connect-workbuddy's `src/dsml-recovery.ts`, which is a TypeScript port
of the same file and learned them the expensive way:

  1. CLOSE BEFORE COMMIT — a call exists only after its closing tag arrives. An
     unclosed block is a truncated turn, not a call, and is returned as text.
  2. NAME MUST BE DECLARED — the tool name must be in THIS request's `tools`.
     A name that was never offered is not a call we may invent.
  3. NO TOOLS, NO RECOVERY — a request that declared no tools cannot produce a
     call; the caller must not even try.
  4. ANY DOUBT ROLLS BACK — unparsable arguments, missing name, a name that
     contradicts a pinned `tool_choice`: the block goes out as text, verbatim.
     Dropping it would delete content the user cannot see missing.

Gate 4 is why `recover_calls` returns the original text on every rejection path
instead of a cleaned-up version: a check that silently swallows text looks
exactly like a check that passes.
"""

import re
import json
import uuid
import html
from typing import Dict, List, Any, Optional, Tuple
from dataclasses import dataclass


# ============================================================================
# 数据结构
# ============================================================================

@dataclass
class ToolMarkupTag:
    """工具标记标签"""
    start: int
    end: int
    name_start: int
    name_end: int
    name: str
    closing: bool
    self_closing: bool
    dsml_like: bool
    canonical: bool
    attributes: str = ""


@dataclass
class XMLElementBlock:
    """XML 元素块"""
    start: int
    end: int
    attrs: str
    body: str


@dataclass
class ParsedToolCall:
    """解析后的工具调用"""
    id: str
    type: str
    function: Dict[str, Any]


# ============================================================================
# 常量定义
# ============================================================================

DSML_MARKER = "｜｜DSML｜｜"
DSML_VARIANTS = ["｜｜DSML｜｜", "||DSML||", "|DSML|"]

TOOL_MARKUP_NAMES = [
    ("tool_calls", "tool_calls", False),
    ("tool-calls", "tool_calls", True),
    ("toolcalls", "tool_calls", True),
    # `calls` is the short spelling some upstream builds emit as the CLOSING tag
    # while opening with `tool_calls`. A block whose closer is spelled differently
    # from its opener never matched, so the recovered call was dropped.
    ("calls", "tool_calls", True),
    ("invoke", "invoke", False),
    ("parameter", "parameter", False),
]

FENCE_MARKERS = ["```", "~~~"]
CDATA_START = "<![CDATA["
CDATA_END = "]]>"
COMMENT_START = "<!--"
COMMENT_END = "-->"


# ============================================================================
# 忽略区域检测
# ============================================================================

def skip_xml_ignored_section(text: str, i: int) -> Tuple[int, bool, bool]:
    """
    跳过 XML 忽略区域（CDATA、注释、处理指令）
    返回: (next_position, advanced, blocked)
    """
    if i >= len(text):
        return i, False, False
    
    if text[i:i+9] == CDATA_START:
        end = text.find(CDATA_END, i + 9)
        if end == -1:
            return len(text), False, True
        return end + 3, True, False
    
    if text[i:i+4] == COMMENT_START:
        end = text.find(COMMENT_END, i + 4)
        if end == -1:
            return len(text), False, True
        return end + 3, True, False
    
    if i + 1 < len(text) and text[i:i+2] == "<?":
        end = text.find("?>", i + 2)
        if end == -1:
            return len(text), False, True
        return end + 2, True, False
    
    return i, False, False


def markdown_code_span_end(text: str, start: int) -> Tuple[int, bool]:
    """检查是否是内联代码开始，如果是则找到结束位置"""
    if start >= len(text) or text[start] != '`':
        return start, False
    
    tick_count = 0
    i = start
    while i < len(text) and text[i] == '`':
        tick_count += 1
        i += 1
    
    if tick_count >= 3:
        return start, False
    
    end = i
    while end < len(text):
        if text[end] == '`':
            end_tick_count = 0
            j = end
            while j < len(text) and text[j] == '`':
                end_tick_count += 1
                j += 1
            
            if end_tick_count == tick_count:
                return j, True
            
            end = j
        else:
            end += 1
    
    return len(text), False


def last_unclosed_code_span(text: str) -> int:
    """返回最后一个未闭合的单/双反引号 code span 起始位置；无则 -1。

    流式场景下，内联代码 `` `<tool_calls>` `` 的反引号与标签会跨 chunk 到达，
    需要在标签完整前保留开头的反引号，否则 buffer 会丢失「处于代码内」的上下文，
    从而把 `<tool_calls>` 误判为工具调用开标签。
    """
    last = -1
    i = 0
    while i < len(text):
        if text[i] != '`':
            i += 1
            continue
        tick_count = 0
        j = i
        while j < len(text) and text[j] == '`':
            tick_count += 1
            j += 1
        if tick_count >= 3:
            i = j  # 三反引号 fence，交给 is_inside_markdown_fence 处理
            continue
        end, found = markdown_code_span_end(text, i)
        if found:
            i = end
            continue
        last = i  # 未闭合的单/双反引号
        i = j
    return last


def is_inside_markdown_fence(text: str, pos: int) -> bool:
    """检查位置是否在 Markdown fence 块内"""
    fence_depth = 0
    current_fence = None
    i = 0
    
    while i < pos:
        if i == 0 or text[i-1] == '\n':
            for marker in FENCE_MARKERS:
                if text[i:i+len(marker)] == marker:
                    if current_fence is None:
                        current_fence = marker
                        fence_depth += 1
                        line_end = text.find('\n', i)
                        if line_end == -1:
                            i = len(text)
                        else:
                            i = line_end + 1
                        break
                    elif text[i:i+len(current_fence)] == current_fence:
                        fence_depth -= 1
                        if fence_depth == 0:
                            current_fence = None
                        i = text.find('\n', i)
                        if i == -1:
                            i = len(text)
                        else:
                            i += 1
                        break
            else:
                i += 1
        else:
            i += 1
    
    return fence_depth > 0


# ============================================================================
# 标签扫描
# ============================================================================

def normalize_fullwidth_ascii(text: str, start: int) -> Tuple[str, int]:
    """标准化全角 ASCII 字符"""
    if start >= len(text):
        return "", 0
    
    ch = text[start]
    code = ord(ch)
    
    if 0xFF01 <= code <= 0xFF5E:
        normalized = chr(code - 0xFEE0)
        return normalized, 1
    
    return ch, 1


def has_dsml_prefix_at(text: str, start: int) -> bool:
    """检查位置是否是 DSML 前缀"""
    for variant in DSML_VARIANTS:
        if text[start:start+len(variant)] == variant:
            return True
    
    if start + 8 < len(text):
        normalized = ""
        pos = start
        for _ in range(8):
            ch, length = normalize_fullwidth_ascii(text, pos)
            normalized += ch
            pos += length
        
        if normalized in DSML_VARIANTS:
            return True
    
    return False


def consume_dsml_prefix(text: str, idx: int) -> Tuple[int, bool]:
    """
    消费 DSML 前缀
    返回: (next_position, found)
    """
    for variant in DSML_VARIANTS:
        if text[idx:idx+len(variant)] == variant:
            return idx + len(variant), True
    
    if idx + 8 < len(text):
        normalized = ""
        pos = idx
        for _ in range(8):
            ch, length = normalize_fullwidth_ascii(text, pos)
            normalized += ch
            pos += length
        
        if normalized in DSML_VARIANTS:
            return pos, True
    
    return idx, False


def match_tool_markup_name(text: str, start: int) -> Tuple[str, int, bool]:
    """
    匹配工具标记名称（✅ 修复：支持任意标签名）
    
    返回: (canonical_name, end_position, is_dsml_like)
    """
    dsml_like = False
    idx = start
    
    if has_dsml_prefix_at(text, idx):
        idx, _ = consume_dsml_prefix(text, idx)
        dsml_like = True
    
    name_start = idx
    name_end = idx
    
    while name_end < len(text):
        ch = text[name_end]
        if ch.isalnum() or ch in ('_', '-'):
            name_end += 1
        else:
            break
    
    if name_end == name_start:
        return "", start, False
    
    raw_name = text[name_start:name_end].lower()
    
    # 查找标准化名称（特殊标签）
    for raw, canonical, dsml_only in TOOL_MARKUP_NAMES:
        if raw_name == raw:
            if dsml_only and not dsml_like:
                continue
            return canonical, name_end, dsml_like
    
    # ✅ 关键修复：任意其他标签名也接受（用于参数标签如 <cmd>, <path> 等）
    return raw_name, name_end, dsml_like


def scan_tool_markup_tag_at(text: str, start: int) -> Tuple[Optional[ToolMarkupTag], bool]:
    """在指定位置扫描工具标记标签"""
    if start >= len(text) or text[start] != '<':
        return None, False
    
    idx = start + 1
    
    closing = False
    if idx < len(text) and text[idx] == '/':
        closing = True
        idx += 1
    
    while idx < len(text) and text[idx] in (' ', '\t', '\r', '\n'):
        idx += 1
    
    if idx >= len(text):
        return None, False
    
    name_start = idx
    canonical_name, name_end, dsml_like = match_tool_markup_name(text, idx)
    
    if not canonical_name:
        return None, False
    
    idx = name_end
    attr_start = idx
    self_closing = False
    
    while idx < len(text):
        ch = text[idx]
        
        if ch == '>':
            attrs = text[attr_start:idx].strip()
            return ToolMarkupTag(
                start=start,
                end=idx,
                name_start=name_start,
                name_end=name_end,
                name=canonical_name,
                closing=closing,
                self_closing=self_closing,
                dsml_like=dsml_like,
                canonical=not dsml_like,
                attributes=attrs
            ), True
        
        if ch == '/' and idx + 1 < len(text) and text[idx + 1] == '>':
            self_closing = True
            attrs = text[attr_start:idx].strip()
            return ToolMarkupTag(
                start=start,
                end=idx + 1,
                name_start=name_start,
                name_end=name_end,
                name=canonical_name,
                closing=closing,
                self_closing=self_closing,
                dsml_like=dsml_like,
                canonical=not dsml_like,
                attributes=attrs
            ), True
        
        idx += 1
    
    return None, False


def find_tool_markup_tag_outside_ignored(text: str, start: int) -> Tuple[Optional[ToolMarkupTag], bool]:
    """从指定位置开始查找下一个工具标记标签（跳过忽略区域）"""
    i = max(start, 0)
    
    while i < len(text):
        next_pos, advanced, blocked = skip_xml_ignored_section(text, i)
        if blocked:
            return None, False
        if advanced:
            i = next_pos
            continue
        
        if text[i] == '`':
            end, found = markdown_code_span_end(text, i)
            if found:
                i = end
                continue
            elif end == len(text) and not is_inside_markdown_fence(text, i):
                # 未闭合的单/双反引号 code span（流式下闭合符尚未到达）：
                # 剩余内容视为代码，不再识别工具调用标签，避免把内联代码里的
                # `<tool_calls>` 误判为工具调用开标签而被扣留到流末尾。
                # 注意排除 fence 内的反引号（fence 由 is_inside_markdown_fence 处理）。
                return None, False
            # end == start（三反引号 fence 首字节）或处于 fence 内：交给 is_inside_markdown_fence 处理
        
        if is_inside_markdown_fence(text, i):
            line_end = text.find('\n', i)
            if line_end == -1:
                return None, False
            i = line_end + 1
            continue
        
        tag, found = scan_tool_markup_tag_at(text, i)
        if found:
            return tag, True
        
        i += 1
    
    return None, False


def find_matching_tool_markup_close(text: str, open_tag: ToolMarkupTag) -> Tuple[Optional[ToolMarkupTag], bool]:
    """Find the tag that closes `open_tag`.

    Matched on the CANONICAL name, not the raw one: some upstream builds open with
    `tool_calls` and close with `calls`, and comparing raw names meant the close was
    never found — the block stayed in the text and the recovered call was dropped, so a
    tool-using turn looked like the model had simply answered without calling anything.
    """
    depth = 1
    i = open_tag.end + 1
    target = getattr(open_tag, "canonical", None) or open_tag.name

    while i < len(text):
        tag, found = find_tool_markup_tag_outside_ignored(text, i)
        if not found:
            break

        tag_name = getattr(tag, "canonical", None) or tag.name
        if tag_name == target or tag.name == open_tag.name:
            if tag.closing:
                depth -= 1
                if depth == 0:
                    return tag, True
            elif not getattr(tag, "self_closing", False):
                # A SELF-CLOSING tag opens nothing, so counting it as a level made the depth
                # overhead and the closer was never found. Verified: `<invoke name="a"/>` inside a
                # block left `find_matching_tool_markup_close` returning (None, False), so a block
                # with one self-closing child was never matched as a block — and the markup that
                # followed stayed in the reply as text.
                depth += 1

        i = tag.end + 1

    return None, False


# ============================================================================
# 属性解析
# ============================================================================

def parse_xml_attributes(attrs_text: str) -> Dict[str, str]:
    """解析 XML 属性"""
    attrs = {}
    # 修复正则表达式以支持 - 和 :
    pattern = r'([a-z0-9_:-]+)\s*=\s*["\']([^"\']*)["\']'
    
    for match in re.finditer(pattern, attrs_text, re.IGNORECASE):
        key = match.group(1)
        value = match.group(2)
        attrs[key] = html.unescape(value)
    
    return attrs


# ============================================================================
# 参数解析（✅ 修复）
# ============================================================================

def parse_invoke_parameters(invoke_body: str) -> Dict[str, Any]:
    """
    递归解析 <invoke> 内的参数
    
    支持：
    - CDATA 块：<![CDATA[value]]> （优先级最高，不进行 HTML 解码）
    - DSML 参数：<||DSML||parameter name="cmd">value</||DSML||parameter>
    - 简单标签：<cmd>value</cmd>
    - 嵌套结构
    """
    params = {}
    i = 0
    
    while i < len(invoke_body):
        # 跳过空白
        while i < len(invoke_body) and invoke_body[i] in (' ', '\t', '\r', '\n'):
            i += 1
        
        if i >= len(invoke_body):
            break
        
        # 查找下一个开标签
        tag_start = invoke_body.find('<', i)
        if tag_start == -1:
            break
        
        # 扫描标签
        tag, found = scan_tool_markup_tag_at(invoke_body, tag_start)
        if not found or tag.closing:
            i = tag_start + 1
            continue
        
        # 查找匹配的闭标签
        close_tag, found_close = find_matching_tool_markup_close(invoke_body, tag)
        if not found_close:
            i = tag.end + 1
            continue
        
        # 提取参数名和值
        param_name = None
        
        # 方法 1: <||DSML||parameter name="cmd">...</||DSML||parameter> (优先级高)
        if tag.name == "parameter":
            attrs = parse_xml_attributes(tag.attributes)
            param_name = attrs.get("name")
            
            if param_name:
                value_start = tag.end + 1
                value_end = close_tag.start
                value_text = invoke_body[value_start:value_end].strip()
                
                # 优先检测 CDATA 块
                if value_text.startswith("<![CDATA[") and value_text.endswith("]]>"):
                    # CDATA 块：提取原始内容，不进行 HTML 解码
                    params[param_name] = value_text[9:-3]
                else:
                    params[param_name] = html.unescape(value_text)
        else:
            # 方法 2: <cmd>...</cmd> (仅当参数名尚未存在时)
            param_name = tag.name
            
            if param_name and param_name not in params:
                value_start = tag.end + 1
                value_end = close_tag.start
                value_text = invoke_body[value_start:value_end].strip()
                
                # 优先检测 CDATA 块
                if value_text.startswith("<![CDATA[") and value_text.endswith("]]>"):
                    # CDATA 块：提取原始内容，不进行 HTML 解码
                    params[param_name] = value_text[9:-3]
                    i = close_tag.end + 1
                    continue
                
                # 检查值是否包含 XML 子元素
                has_complete_tags = False
                if '<' in value_text and '>' in value_text:
                    # 简单检测：查找是否有成对的标签
                    test_tag, test_found = scan_tool_markup_tag_at(value_text, value_text.find('<'))
                    if test_found and not test_tag.closing:
                        test_close, test_close_found = find_matching_tool_markup_close(value_text, test_tag)
                        has_complete_tags = test_close_found
                
                if has_complete_tags:
                    nested_params = parse_invoke_parameters(value_text)
                    if nested_params:
                        params[param_name] = nested_params
                    else:
                        params[param_name] = html.unescape(value_text)
                else:
                    # 纯文本或不完整的 XML，作为字符串处理
                    params[param_name] = html.unescape(value_text)
        
        i = close_tag.end + 1
    
    return params

def parse_single_xml_tool_call(block: XMLElementBlock) -> Tuple[Optional[ParsedToolCall], bool]:
    """解析单个 XML 工具调用块"""
    attrs = parse_xml_attributes(block.attrs)
    tool_name = attrs.get("name")
    
    if not tool_name:
        return None, False
    
    params = parse_invoke_parameters(block.body)
    
    tool_call = ParsedToolCall(
        id=f"call_{uuid.uuid4().hex[:24]}",
        type="function",
        function={
            "name": tool_name,
            "arguments": json.dumps(params, ensure_ascii=False)
        }
    )
    
    return tool_call, True


# ============================================================================
# 工具调用解析
def find_invoke_blocks(text: str) -> List[XMLElementBlock]:
    """查找所有 <invoke> 块"""
    blocks = []
    i = 0
    
    while i < len(text):
        tag, found = find_tool_markup_tag_outside_ignored(text, i)
        if not found:
            break
        
        if tag.name == "invoke" and not tag.closing:
            close_tag, found_close = find_matching_tool_markup_close(text, tag)
            if found_close:
                blocks.append(XMLElementBlock(
                    start=tag.start,
                    end=close_tag.end + 1,
                    attrs=tag.attributes,
                    body=text[tag.end + 1:close_tag.start]
                ))
                i = close_tag.end + 1
            else:
                i = tag.end + 1
        else:
            i = tag.end + 1
    
    return blocks


def parse_xml_tool_calls(text: str) -> List[ParsedToolCall]:
    """解析 XML 格式的工具调用"""
    tool_calls = []
    invoke_blocks = find_invoke_blocks(text)
    
    for block in invoke_blocks:
        call, ok = parse_single_xml_tool_call(block)
        if ok:
            tool_calls.append(call)
    
    return tool_calls


# ============================================================================
# 自动修复
# ============================================================================

def repair_missing_tool_calls_wrapper(text: str) -> str:
    """自动修复缺失的 <tool_calls> 包装器"""
    # 检查是否已经有 <tool_calls> 包装器
    i = 0
    while i < len(text):
        tag, found = find_tool_markup_tag_outside_ignored(text, i)
        if not found:
            break
        
        if tag.name == "tool_calls" and not tag.closing:
            return text
        
        i = tag.end + 1
    
    # 查找第一个 <invoke> 标签
    i = 0
    first_invoke = None
    while i < len(text):
        tag, found = find_tool_markup_tag_outside_ignored(text, i)
        if not found:
            break
        
        if tag.name == "invoke" and not tag.closing:
            first_invoke = tag
            break
        
        i = tag.end + 1
    
    if not first_invoke:
        return text
    
    # 查找最后一个 </invoke> 闭标签
    last_close_pos = -1
    i = len(text) - 1
    while i >= 0:
        if text[i:i+8] == "</invoke":
            end = text.find('>', i)
            if end != -1:
                last_close_pos = end
                break
        i -= 1
    
    if last_close_pos == -1:
        return text
    
    # 添加包装器
    prefix = text[:first_invoke.start]
    body = text[first_invoke.start:last_close_pos + 1]
    suffix = text[last_close_pos + 1:]
    
    return f"{prefix}<tool_calls>{body}</tool_calls>{suffix}"


# ============================================================================
# 统一解析接口
# ============================================================================

def parse_tool_calls(text: str, auto_repair: bool = True) -> List[Dict[str, Any]]:
    """解析工具调用（统一入口）"""
    if auto_repair:
        text = repair_missing_tool_calls_wrapper(text)
    
    parsed_calls = parse_xml_tool_calls(text)
    
    result = []
    for call in parsed_calls:
        result.append({
            "id": call.id,
            "type": call.type,
            "function": call.function
        })
    
    return result


#: A closing marker on its own. Deliberately loose about the spelling: the models in use emit
#: `</|DSML| calls>`, `</|DSML| invoke>`, `</calls>` and `</invoke>`, and a closer that is not
#: matched to an opener is debris in every one of those spellings.
_LONE_CLOSER = re.compile(
    r"</\s*(?:\|DSML\|\s*)?(?:invoke|tool_calls|calls|parameter|tool)\s*>",
    re.IGNORECASE)

#: A qualified opening marker that the block parser does not recognise. The parsed form is
#: `<tool_calls><invoke ...>` with no prefix, so a model that emits `<|DSML| invoke ...>` produces
#: a tag the walker never matches — and the whole thing reaches the reader as text. Removed here
#: rather than by widening the parser: the parser decides what to EXECUTE, and teaching it to
#: accept a malformed spelling would risk running something the model did not mean as a call.
_QUALIFIED_OPENER = re.compile(
    r"<\s*\|\s*DSML\s*\|\s*[^>]{0,200}?>",
    re.IGNORECASE)

#: A marker that was cut off mid-emission, e.g. `<|DSML| invo` at end of stream. The alternatives
#: are the known markers AND their truncated forms, because that is exactly what a cut-off marker
#: looks like — requiring a complete word would never match the case this exists for. Four-letter
#: prefixes are the floor: shorter ones would match ordinary prose.
_UNFINISHED_TAIL = re.compile(
    r"<\s*\|?\s*(?:DSML)?\s*\|?\s*"
    r"(?:invoke|invo|tool_calls|tool|parameter|para|calls|call)\s*[a-z_]*\s*$",
    re.IGNORECASE)


def strip_lone_closers(text: str) -> str:
    """Remove closing markers that have no opener.

    A block's own closer is consumed by the block walker; anything left over closed nothing and
    must not reach the reader.
    """
    if not text:
        return text
    return _LONE_CLOSER.sub("", text)


def drop_unfinished_marker_tail(text: str) -> str:
    """Remove a marker cut off at the END of the stream.

    Only at the end: the same characters mid-sentence may be a deliberate mention of the
    protocol, and truncating there would delete real text.
    """
    if not text:
        return text
    trimmed = _UNFINISHED_TAIL.sub("", text.rstrip())
    return trimmed if trimmed != text.rstrip() else text


def strip_qualified_openers(text: str) -> str:
    """Remove `<|DSML| ...>` markers the block parser does not recognise.

    The parsed form carries no prefix, so this spelling is malformed output. Removing it here
    keeps the parser's contract unchanged: the parser decides what to execute, and a malformed
    tag must not become a call.
    """
    if not text:
        return text
    return _QUALIFIED_OPENER.sub("", text)


def clean_markup_debris(text: str) -> str:
    """All three passes, in the order that leaves no debris behind."""
    return strip_lone_closers(
        strip_qualified_openers(drop_unfinished_marker_tail(text))).strip()


def remove_tool_call_markup(text: str) -> str:
    """从文本中移除所有工具调用标记"""
    result = []
    i = 0
    
    while i < len(text):
        tag, found = find_tool_markup_tag_outside_ignored(text, i)
        
        if not found:
            result.append(text[i:])
            break
        
        if tag.name == "tool_calls" and not tag.closing:
            result.append(text[i:tag.start])
            
            close_tag, found_close = find_matching_tool_markup_close(text, tag)
            
            if found_close:
                i = close_tag.end + 1
            else:
                i = tag.end + 1
        else:
            result.append(text[i:tag.start])
            i = tag.end + 1
    
    return clean_markup_debris(''.join(result))


# ============================================================================
# 流式缓冲器
# ============================================================================

class ToolCallStreamBuffer:
    """工具调用流式缓冲器（生产级）"""
    
    def __init__(self):
        self.buffer = ""
        self.detected_calls: List[Dict[str, Any]] = []
        self.calls_emitted = False
        # The raw block behind the last emitted calls, so a caller that rejects them
        # (gate 2/4) can emit the block as text instead of dropping content.
        self.last_block = ""
    
    def add_chunk(self, content: str) -> Tuple[str, Optional[List[Dict[str, Any]]]]:
        """
        添加一个 chunk 的 content
        
        返回: (应该输出的 content, tool_calls 或 None)
        """
        self.buffer += content
        
        # 尝试查找完整的 <tool_calls>...</tool_calls>
        i = 0
        while i < len(self.buffer):
            tag, found = find_tool_markup_tag_outside_ignored(self.buffer, i)
            if not found:
                break
            
            if tag.name == "tool_calls" and not tag.closing:
                close_tag, found_close = find_matching_tool_markup_close(self.buffer, tag)
                
                if found_close:
                    block = self.buffer[tag.start:close_tag.end + 1]
                    calls = parse_tool_calls(block, auto_repair=False)
                    
                    if calls:
                        self.detected_calls = calls
                        self.calls_emitted = True
                        self.last_block = block

                        prefix = self.buffer[:tag.start]
                        suffix = self.buffer[close_tag.end + 1:]
                        
                        # 【修复】保留闭标签之后的文本，避免同 chunk 内跟随的内容被丢弃
                        self.buffer = suffix
                        
                        return prefix.strip(), calls
                else:
                    # 还没有完整的闭标签，继续等待
                    return "", None
            
            i = tag.end + 1
        
        # 尝试查找独立的 <invoke>...</invoke>（自动修复模式）
        i = 0
        while i < len(self.buffer):
            tag, found = find_tool_markup_tag_outside_ignored(self.buffer, i)
            if not found:
                break
            
            if tag.name == "invoke" and not tag.closing:
                close_tag, found_close = find_matching_tool_markup_close(self.buffer, tag)
                
                if found_close:
                    block = self.buffer[tag.start:close_tag.end + 1]
                    calls = parse_tool_calls(block, auto_repair=True)
                    
                    if calls:
                        self.detected_calls = calls
                        self.calls_emitted = True
                        self.last_block = block

                        prefix = self.buffer[:tag.start]
                        suffix = self.buffer[close_tag.end + 1:]
                        
                        # 【修复】保留闭标签之后的文本，避免同 chunk 内跟随的内容被丢弃
                        self.buffer = suffix
                        
                        return prefix.strip(), calls
                else:
                    # 还没有完整的闭标签，继续等待
                    return "", None
            
            i = tag.end + 1
        
        # 改进：不再「只要存在 '<' 就整段扣留」。当文本中出现工具调用标签的
        # 示例（如架构文档里写的 `<tool_call><invoke>`）时，原逻辑会把其后
        # 的全部内容永久扣留并在流结束时丢失。
        # 新策略：只扣留「最后一个可能正在生成工具调用标签」的后缀，或「未闭合
        # 内联代码 span」的后缀，先吐出此前的内容；若残留片段并非工具调用开头，
        # 则整段作为普通文本发出。
        last_lt = self.buffer.rfind('<')
        last_tick = last_unclosed_code_span(self.buffer)

        hold_from = len(self.buffer)
        if last_lt != -1 and self._is_tool_call_start(self.buffer[last_lt:]):
            hold_from = last_lt
        if last_tick != -1:
            hold_from = min(hold_from, last_tick)

        if hold_from >= len(self.buffer):
            output = self.buffer
            self.buffer = ""
            return output, None

        prefix = self.buffer[:hold_from]
        self.buffer = self.buffer[hold_from:]
        if prefix:
            return prefix, None
        return "", None

    def _is_tool_call_start(self, tail: str) -> bool:
        """
        判断以 '<' 开头的 tail 是否可能是「正在流式生成的工具调用标签」开头。
        仅对已知的块级标签（tool_calls / invoke 及其变体、DSML 前缀）做保守前缀
        匹配，避免把 '<50%'、'a < b' 这类普通文本中的 '<' 误判为工具调用。
        """
        if not tail.startswith('<'):
            return False
        # 若 tail 里已含 '>'，说明 '<' 开头的标签已闭合（如内联代码 `<tool_calls>`），
        # 不是「正在生成的标签开头」，不应扣留。
        if '>' in tail:
            return False
        body = tail[1:]
        # 去掉可选的 DSML 标记前缀（全角/半角变体）
        for variant in DSML_VARIANTS:
            if body.startswith(variant):
                body = body[len(variant):]
                break
        body = body.lstrip().lower()
        if not body:
            # 形如 "<" 或 "<｜｜DSML｜｜>" 且标签名尚未到达：仍可能是工具调用开头
            return True
        for opener in ("tool", "invoke", "tool_calls", "tool-calls",
                       "toolcalls", "tool_call", "tool-call"):
            if opener.startswith(body) or body.startswith(opener):
                return True
        return False

    def flush(self) -> str:
        """
        流结束时强制刷新残留缓冲区。
        将仍留在 buffer 中的内容（可能是被误扣留的普通文本，或未完成/被截断的
        工具调用片段）作为纯文本一次性吐出，避免内容永久丢失。
        """
        leftover = self.buffer
        self.buffer = ""
        return leftover

    def should_emit_tool_calls(self) -> bool:
        """是否应该发送 tool_calls"""
        return self.calls_emitted
    
    def get_detected_calls(self) -> List[Dict[str, Any]]:
        """获取已检测的工具调用"""
        return self.detected_calls


# ============================================================================
# 向后兼容别名
# ============================================================================

UnifiedToolCallBuffer = ToolCallStreamBuffer
DSMLStreamBuffer = ToolCallStreamBuffer

# 向后兼容函数名
parse_all_tool_calls = parse_tool_calls
remove_all_tool_call_markers = remove_tool_call_markup



# ============================================================================
# The four gates
# ============================================================================

def declared_names(tools: Any) -> set[str]:
    """Tool names this request actually offered.

    Gate 3's input. An empty set means "this request declared no tools", which
    includes `tool_choice: "none"` after the caller stripped them — recovery
    must not run at all in that case.
    """
    names: set[str] = set()
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        fn = tool.get("function") if isinstance(tool.get("function"), dict) else tool
        name = fn.get("name")
        if isinstance(name, str) and name.strip():
            names.add(name.strip())
    return names


def pinned_name(tool_choice: Any) -> str | None:
    """The single tool a tool_choice pinned, if it pinned one."""
    if isinstance(tool_choice, dict):
        fn = tool_choice.get("function") or {}
        if isinstance(fn, dict):
            name = fn.get("name")
            if isinstance(name, str) and name.strip():
                return name.strip()
    return None


def recover_calls(
    text: str,
    declared: set[str],
    *,
    tool_choice: Any = None,
) -> tuple[str, list[dict[str, Any]], str]:
    """Turn markup in assistant text into calls, or hand the text back untouched.

    Returns ``(text, calls, verdict)``. On every rejection path the text is the
    ORIGINAL string, not a cleaned one — gate 4 says show it, not hide it.
    """
    if not isinstance(text, str) or "<" not in text:
        return text, [], "no-markup"
    if not declared:
        return text, [], "no-declared-tools"

    parsed = parse_tool_calls(text)
    if not parsed:
        return text, [], "unparsable"

    pin = pinned_name(tool_choice)
    calls: list[dict[str, Any]] = []
    for call in parsed:
        fn = call.get("function") or {}
        name = fn.get("name")
        raw_args = fn.get("arguments")
        if not isinstance(name, str) or not name.strip():
            return text, [], "missing-name"
        name = name.strip()
        if name not in declared:
            return text, [], f"undeclared:{name}"
        if pin and name != pin:
            return text, [], f"tool-choice:{name}"
        if isinstance(raw_args, str):
            try:
                decoded = json.loads(raw_args)
            except ValueError:
                return text, [], "bad-arguments"
        else:
            decoded = raw_args
        if not isinstance(decoded, dict):
            return text, [], "bad-arguments"
        calls.append({
            "id": call.get("id") or f"call_{uuid.uuid4().hex[:24]}",
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(decoded, ensure_ascii=False)},
        })

    return remove_tool_call_markup(text), calls, "recovered"


class StreamRecoverer:
    """Recovers DSML from a streaming response, one content delta at a time.

    Wraps the ported buffer so the gates apply to the stream too: a block only
    becomes a call once its closing tag arrived (gate 1), the name is declared
    (gate 2), the arguments parse (gate 4). A rejected block is returned as
    text instead of being swallowed.
    """

    def __init__(self, declared: set[str], *, tool_choice: Any = None) -> None:
        self.declared = set(declared)
        self.pin = pinned_name(tool_choice)
        self._buffer = ToolCallStreamBuffer()
        self.recovered = 0
        self.rejected = ""
        # 诊断计数：上游把调用写成正文这件事本身要可观测。
        # 只统计"看到了 markup"，不保存任何正文内容。
        self.markup_seen = 0
        self.rejections: list[str] = []

    def _accept(self, calls: list[dict[str, Any]]) -> tuple[bool, str]:
        if not self.declared:
            return False, "no-declared-tools"
        for call in calls:
            fn = call.get("function") or {}
            name = (fn.get("name") or "").strip()
            if not name:
                return False, "missing-name"
            if name not in self.declared:
                return False, f"undeclared:{name}"
            if self.pin and name != self.pin:
                return False, f"tool-choice:{name}"
            raw = fn.get("arguments")
            try:
                decoded = json.loads(raw) if isinstance(raw, str) else raw
            except ValueError:
                return False, "bad-arguments"
            if not isinstance(decoded, dict):
                return False, "bad-arguments"
        return True, "recovered"

    def feed(self, content: str) -> tuple[str, list[dict[str, Any]] | None]:
        """Feed one delta's text. Returns (text to emit, calls or None)."""
        if not isinstance(content, str) or not content:
            return "", None
        text, calls = self._buffer.add_chunk(content)
        if not calls:
            return text, None

        self.markup_seen += 1
        ok, verdict = self._accept(calls)
        if not ok:
            self.rejected = verdict
            self.rejections.append(verdict)
            block = getattr(self._buffer, "last_block", "") or ""
            return text + block, None

        self.recovered += len(calls)
        return text, calls

    def flush(self) -> str:
        """Everything still held at end of stream, as plain text."""
        return self._buffer.flush()


class SseTransformer:
    """Rewrites an SSE byte stream so a recovered call arrives as `tool_calls`.

    The shim forwards the upstream's bytes as they come, so this sits between
    the socket and the client: it re-frames whole lines, decodes the ones that
    carry `delta.content`, and only re-serialises the frames it actually
    changes. Heartbeats, `[DONE]` and any frame without text pass through
    byte-for-byte — a transformer that re-encodes everything it touches will
    eventually change something it did not mean to.

    A frame whose text was entirely held back (a block that might still turn
    out to be a call) is dropped, not emitted empty: an empty content delta is
    a token boundary the client would show as a stall.
    """

    def __init__(self, recoverer: StreamRecoverer) -> None:
        self.recoverer = recoverer
        self._pending = b""
        self._index = 0
        # `_line` answers `[DONE]` by flushing the recoverer's held-back text.
        # `finish()` also flushes it, so without this flag a stream ending on a
        # trailing `data: [DONE]` with no newline would flush twice. (`flush()`
        # clears its buffer, so the second call is empty — the flag just keeps the
        # control flow honest.) It also marks "we are inside finish()", which is
        # how `_line` knows not to recurse into the pending buffer.
        self._finishing = False

    # -- byte plumbing -------------------------------------------------------
    def push(self, data: bytes) -> bytes:
        self._pending += data
        out = bytearray()
        while b"\n" in self._pending:
            line, self._pending = self._pending.split(b"\n", 1)
            out += self._line(line)
        return bytes(out)

    def finish(self) -> bytes:
        out = bytearray()
        if self._pending:
            line, self._pending = self._pending, b""
            was_finishing = self._finishing
            self._finishing = True
            try:
                out += self._line(line)
            finally:
                self._finishing = was_finishing
        out += self._tail()
        return bytes(out)

    def _tail(self) -> bytes:
        """Whatever the recoverer still holds, as one final delta.

        Split out of `finish()` because `[DONE]` also needs it: the held-back text
        must be emitted BEFORE the terminator, or the client sees an answer that
        ends and then continues. It deliberately does not touch `_pending` — the
        earlier version called the whole of `finish()` from `_line`, which consumed
        the bytes buffered AFTER `[DONE]` and emitted them ahead of it.
        """
        tail = self.recoverer.flush()
        return self._delta(tail, None) if tail else b""

    # -- frame handling ------------------------------------------------------
    def _line(self, line: bytes) -> bytes:
        if not line.strip():
            return line + b"\n"
        if not line.startswith(b"data:"):
            return line + b"\n"          # heartbeat / comment / id
        payload = line[5:].strip()
        if not payload or payload == b"[DONE]":
            if payload == b"[DONE]" and not self._finishing:
                # Flush the held-back text ahead of the terminator, and leave
                # `_pending` alone: anything buffered after `[DONE]` belongs after it.
                return self._tail() + line + b"\n"
            return line + b"\n"
        try:
            doc = json.loads(payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return line + b"\n"
        if not isinstance(doc, dict):
            return line + b"\n"

        choices = doc.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            return line + b"\n"
        choice = choices[0]
        delta = choice.get("delta")
        if not isinstance(delta, dict):
            return line + b"\n"

        content = delta.get("content")
        changed = False
        if isinstance(content, str) and content:
            text, calls = self.recoverer.feed(content)
            if calls:
                delta["content"] = text or None
                delta["tool_calls"] = self._calls(calls)
                changed = True
            elif not text:
                return b""            # held back: see class docstring
            elif text != content:
                delta["content"] = text
                changed = True

        if self.recoverer.recovered and choice.get("finish_reason") == "stop":
            choice["finish_reason"] = "tool_calls"
            changed = True

        if not changed:
            # Re-encoding a frame we did not change is how a proxy grows bugs:
            # key order, whitespace and vendor fields are all someone's input.
            return line + b"\n"

        return b"data: " + json.dumps(doc, ensure_ascii=False).encode("utf-8") + b"\n\n"

    def _delta(self, text: str, calls: list[dict[str, Any]] | None) -> bytes:
        delta: dict[str, Any] = {"content": text}
        if calls:
            delta["tool_calls"] = self._calls(calls)
        doc = {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
        return b"data: " + json.dumps(doc, ensure_ascii=False).encode("utf-8") + b"\n\n"

    def _calls(self, calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for call in calls:
            out.append({
                "index": self._index,
                "id": call["id"],
                "type": "function",
                "function": call["function"],
            })
            self._index += 1
        return out

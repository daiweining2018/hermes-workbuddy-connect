"""模型**原生**多模态能力表（对应上游 `native-modality.ts`）。

参考：dsh-connect-workbuddy（MIT, LaoDing）— `src/native-modality.ts` 的
`NATIVE_MODALITY_BY_MODEL_ID` 与两档证据规则（A 档厂商文档 / B 档上游目录自述）。
改动：无结构改动，按精确 id 逐条搬（不按前缀、不按系列推断）；表内容随上游更新。

## 为什么不能直接用目录里的 `supportsImages`

上游目录里的 `supportsImages` 是**平台**的图片输入声明，不是模型自身能力：
实测在线上数据里，国内 15/16、国际 23/23 个模型都写着 `true`，**包括纯文本模型**。
拿它当"这个模型能不能看图"的答案，会让宿主把图片发给读不了图的模型，
用户拿到 `MODEL_DOES_NOT_SUPPORT_IMAGES`——上游项目正是为此建了这张表。

## 只有两种已确认状态

一个 id 要么被文档明确记为 `multimodal`，要么明确记为 `text`。其余一律 `unknown`，
**必须保持未分类**，不许继承同系列模型的答案，也不许拿平台标记顶替。
用户可以在设置里手工勾选，那是个显式动作；这里的判定只决定**默认值**。

## 表是从哪来的

上游 `NATIVE_MODALITY_BY_MODEL_ID`（reviewed 2026-09-25，另有两个 id 的证据是
上游目录的自述文案），逐条搬过来。新增 id 必须附证据，不许凭系列名推断——
`hy4-preview` 是 `text`，而 GA 的 `hy4free`/`hy4std` 能读图，就是这条规则的由来。
"""

from __future__ import annotations

from typing import Any

#: 被文档确认的模型 id → 原生模态。表里没有的 id 是 `unknown`。
NATIVE_MODALITY_BY_MODEL_ID: dict[str, str] = {
    # ── 文档确认纯文本 ──
    "deepseek-v4-pro": "text",
    "glm-5.1": "text",
    "glm-5.2": "text",
    "glm-5.3": "text",
    "hy3": "text",
    # ── 文档确认原生多模态 ──
    "deepseek-v4.1-flash": "multimodal",
    "glm-5.3-flash": "multimodal",
    "glm-5v-turbo": "multimodal",
    "kimi-k2.6": "multimodal",
    "kimi-k2.7": "multimodal",
    "kimi-k3-1": "multimodal",
    "minimax-m3": "multimodal",
    # Hy4 GA 引入了视觉；`hy4-preview`（旧预览版，纯文本）已从名册消失，
    # 它的 `text` 结论不许被 GA 的 id 继承。
    "hy4free": "multimodal",
    "hy4std": "multimodal",
    # ── 证据较弱的一档：上游目录的自述文案（不是厂商文档）──
    "minimax-m3.1-flash": "multimodal",
    "space-bunny": "multimodal",
}

#: 上游名册里是**路由器**而不是模型的 id。
ROUTER_MODEL_IDS = frozenset({"auto", "default-model"})

UNKNOWN = "unknown"


#: Deployment suffixes the roster appends to an otherwise identical model id. Explicit, not
#: `split("-")[-1]`: a generic strip would reduce `deepseek-v4.1-flash` to `deepseek-v4.1`, which is a
#: different real model, and mis-key it.
DEPLOYMENT_SUFFIXES = ("-lkeap", "-volc", "-taco-completion", "-completion", "-intl", "-cn")


def table_key_for(model_id: str) -> str:
    """The table key this roster id corresponds to, or the id itself when nothing matches.

    Tries the exact id first, then the id with ONE known deployment suffix removed. No other
    transformation: a variant whose suffix is not in the list stays unresolved, which is the rule this
    module was built on.
    """
    key = str(model_id or "").strip()
    if not key:
        return ""
    if key in NATIVE_MODALITY_BY_MODEL_ID:
        return key
    for suffix in DEPLOYMENT_SUFFIXES:
        if key.endswith(suffix):
            base = key[: -len(suffix)]
            if base in NATIVE_MODALITY_BY_MODEL_ID:
                return base
    return key


def is_router_model_id(model_id: str) -> bool:
    return (model_id or "") in ROUTER_MODEL_IDS


def native_modality_of(model_id: str) -> str:
    """`router` | `text` | `multimodal` | `unknown`。精确匹配，绝不按前缀。"""
    if is_router_model_id(model_id):
        return "router"
    # Suffix-aware key: a deployment tag is not a different model, but an UNKNOWN suffix
    # still resolves to unknown — the exact-match rule survives.
    return NATIVE_MODALITY_BY_MODEL_ID.get(table_key_for(model_id), UNKNOWN)


def image_default_for(model_id: str, platform_supports_images: bool | None) -> bool:
    """刷新时是否**预勾选**这个模型的图片框。

    只有文档确认的 `multimodal` 会被预勾选；`text` 明确读不了图；`unknown` 故意留空。
    平台明确说 `false` 仍然有一票否决权——文档说能读图也不能推翻平台的"不行"。
    """
    if platform_supports_images is False:
        return False
    return NATIVE_MODALITY_BY_MODEL_ID.get(table_key_for(model_id)) == "multimodal"


def is_verified(model_id: str) -> bool:
    """这个 id 的能力是否有据可查（`text` 也算有据）。"""
    return native_modality_of(model_id) in {"text", "multimodal"}


def apply_to(capabilities: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """把原生模态结论叠加到能力表上。

    - `supports_vision`：文档说 `multimodal` 才为真；`text` 为假；`unknown` **保留原值**
      （不猜，但也不抹掉用户/平台的既有判断）
    - `vision_verified`：这个结论有没有据可查，UI 用它决定是否显示「未核验」
    """
    for model_id, options in capabilities.items():
        if not isinstance(options, dict):
            continue
        platform = options.get("supports_vision")
        modality = native_modality_of(model_id)
        # 只有"有据可查"的 id 才改写能力位；unknown 保留调用方既有判断（不猜也不抹）。
        # 平台的 false 有一票否决权：文档说能读图，也不能推翻平台的"不允许"。
        if modality in {"text", "multimodal"}:
            options["supports_vision"] = image_default_for(model_id, platform)
        options["vision_verified"] = is_verified(model_id)
        options["native_modality"] = modality
    return capabilities

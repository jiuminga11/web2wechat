"""草稿字段的本地预检。作者名按编辑器的计字方式估算。"""

LIMITS = {"title": ("标题", 32), "author": ("作者", 8), "digest": ("摘要", 120)}


def field_length(key, value):
    if key != "author":
        return len(value)
    # 汉字和全角字符算 1 字，ASCII 算半字，增补字符（如多数 emoji）算 2 字。
    return sum(0.5 if c.isascii() else 2 if ord(c) > 0xffff else 1 for c in value)


def too_long(key, value):
    label, limit = LIMITS[key]
    length = field_length(key, value)
    if length > limit:
        return f"{label}有 {length:g} 字，最多 {limit} 字，请改短后保存"
    return ""

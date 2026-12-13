"""Phone-number masking for desk screens, API responses and logs: +91-90000-00009 -> ********0009."""


def mask_phone(number, keep=4):
    if not number:
        return number
    s = str(number)
    digits = [c for c in s if c.isdigit()]
    if len(digits) <= keep:
        return "*" * len(s)
    return "*" * 8 + "".join(digits[-keep:])

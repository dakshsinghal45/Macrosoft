"""Masking for personal and financial identifiers in logs, reports and stored payloads."""


def mask_value(v):
    s = str(v)
    if len(s) <= 4:
        return "*" * len(s)
    return "*" * (len(s) - 4) + s[-4:]


def mask_obj(obj, fields):
    fields = {f.lower() for f in fields}
    if isinstance(obj, dict):
        return {k: (mask_value(v) if k.lower() in fields and v not in (None, "") else mask_obj(v, fields))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [mask_obj(x, fields) for x in obj]
    return obj

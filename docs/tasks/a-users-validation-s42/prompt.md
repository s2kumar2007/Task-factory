# Tighten email validation

`validate_email(email: str) -> bool` in `shop/users.py` accepts too much. It must return `False` for:

- addresses containing a space (`"a b@shop.com"`),
- addresses with more than one `@` (`"a@@shop.com"`, `"a@b@shop.com"`),
- domains with an empty label: `"a@.com"`, `"a@shop..com"`, `"a@shop.com."`.

Everything accepted before and not listed above stays valid, e.g. `"first.last@shop.example.com"` and `"a@b.co"`; `"nope"` and `"a@b"` stay invalid.

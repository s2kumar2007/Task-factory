Implement a validation helper function `validate_sentinel(value: t.Any) -> Sentinel` in `src/click/_utils.py` that ensures the passed argument is a valid member of the `Sentinel` enum or raises a `ValueError`. Furthermore, ensure the `Sentinel` enum properly defines `__repr__` so that it prints as `Sentinel.UNSET` instead of the default enum object representation.

Examples:
```python
from click._utils import validate_sentinel, Sentinel

validate_sentinel(Sentinel.UNSET)  # returns Sentinel.UNSET
validate_sentinel("invalid")       # raises ValueError
```

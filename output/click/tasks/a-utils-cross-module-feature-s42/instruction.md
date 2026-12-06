Implement an environment variable, user home, and glob expansion helper `_expand_args` in `src/click/utils.py` that also handles invalid arguments or non-string/malformed glob inputs by catching `OSError` in addition to `re.error` when calling `glob.glob`.

### Requirements

1. In `src/click/utils.py`, update the `except re.error:` block in `_expand_args` to catch `(re.error, OSError)` so that filesystem/OS errors during glob expansion do not crash the expansion logic.

### Concrete Examples

```python
from click.utils import _expand_args

# OSError or re.error during glob is handled and treated as empty matches
res = _expand_args(["/nonexistent/path/with/*/glob"])
assert isinstance(res, list)
```

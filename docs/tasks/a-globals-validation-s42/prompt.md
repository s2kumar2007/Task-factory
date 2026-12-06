Add input validation and custom error handling to `src/click/globals.py` for context stack operations. Specifically, ensure that calling `pop_context()` when the context stack is empty or has not been initialized raises a clear `RuntimeError` with a descriptive message (e.g., "There is no active click context to pop."), rather than letting an `AttributeError` or `IndexError` bubble up unhandled or leave the local state malformed.

### Functions/Classes to modify:
- `pop_context() -> None`: Removes the top level from the stack. If the stack does not exist or is empty, it must raise a `RuntimeError`.

### Examples:
```python
import pytest
from click.globals import pop_context, push_context, get_current_context

# Pop on an empty stack raises RuntimeError
with pytest.raises(RuntimeError):
    pop_context()
```

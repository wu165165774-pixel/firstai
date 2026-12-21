from __future__ import annotations

import re


_INSUFFICIENT_BALANCE_MARKER = re.compile(
    r"(?:\berror\s+code\s*:\s*|\bhttp(?:\s+status)?\s*)402\b",
    re.IGNORECASE,
)


def is_insufficient_balance_error(error: BaseException | str) -> bool:
    """Return whether an exception chain contains an HTTP 402 provider error.

    A payment/balance failure cannot be repaired by an automatic retry. Keep
    the search bounded and cycle-safe because SDKs may wrap the original
    provider exception several layers deep.
    """

    if isinstance(error, str):
        return _INSUFFICIENT_BALANCE_MARKER.search(error) is not None

    pending: list[BaseException] = [error]
    seen: set[int] = set()
    while pending and len(seen) < 16:
        current = pending.pop()
        identity = id(current)
        if identity in seen:
            continue
        seen.add(identity)

        if (
            type(getattr(current, "status_code", None)) is int
            and current.status_code == 402
        ) or _INSUFFICIENT_BALANCE_MARKER.search(str(current)) is not None:
            return True

        for related in (current.__cause__, current.__context__):
            if isinstance(related, BaseException) and id(related) not in seen:
                pending.append(related)
    return False

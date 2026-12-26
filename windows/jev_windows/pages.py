"""Join earlier OCR pages to a clean draft, keeping all raw text for safety."""
from .models import ChatSnapshot
from .review_limits import validate_draft
from .i18n import msg


def prepend_page(earlier, current):
    validate_draft(earlier.messages, raw_text=earlier.raw_text)
    if earlier.title != current.title:
        raise ValueError(msg("quick.changed"))
    # Linear prefix matching over (speaker, text). One repeated "OK" is ambiguous.
    pattern = current.messages
    sequence = pattern + [None] + earlier.messages
    prefix = [0] * len(sequence)
    for i in range(1, len(sequence)):
        j = prefix[i-1]
        while j and sequence[i] != sequence[j]:
            j = prefix[j-1]
        prefix[i] = j + int(sequence[i] == sequence[j])
    overlap = prefix[-1] if prefix[-1] >= 2 else 0
    count = len(earlier.messages) - overlap
    if count == 0 or earlier.messages == current.messages:
        raise ValueError(msg("quick.same"))
    messages = earlier.messages[:count] + pattern
    raw = earlier.raw_text + "\n" + current.raw_text
    validate_draft(messages, raw_text=raw)
    def sources(page):
        return page.review_sources or [{} for _ in page.messages]
    # Keep the original page's evidence. Earlier pages are text-only.
    added = [dict(row, id="") for row in sources(earlier)[:count]]
    return ChatSnapshot(current.title, messages, raw, current.background,
                        added + sources(current), current.review_preview), overlap

from datetime import datetime, timezone, timedelta

# Anki/SuperMemo-style gaps by mastery level (in days)
GAPS = {
    1: 1,    # Level 1: 1 day
    2: 3,    # Level 2: 3 days
    3: 7,    # Level 3: 7 days
    4: 14,   # Level 4: 14 days
    5: 30,   # Level 5: 30 days
}


def next_date(level: int):
    days = GAPS.get(level, 30)
    return datetime.now(timezone.utc) + timedelta(days=days)


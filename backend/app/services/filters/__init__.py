"""News and event entry filters. Importing the package registers every filter module listed here."""
from app.services.filters.base import (  # noqa: F401
    MODES, EntryContext, Verdict, as_features, evaluate, first_enforced, mode, register, registered,
)
from app.services.filters import earnings, event, news_shock, red_flag, spy_breadth  # noqa: F401,E402  (each registers itself)

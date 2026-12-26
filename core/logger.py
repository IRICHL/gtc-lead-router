import logging

logger = logging.getLogger("gtc")
# HTTP client logs can contain credential-bearing URLs.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

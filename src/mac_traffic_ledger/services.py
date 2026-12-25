"""Destination service labels shared by collection and reporting."""

from functools import lru_cache

DOMAINS = {
    "ChatGPT / OpenAI": (
        "chatgpt.com",
        "openai.com",
        "oaistatic.com",
        "oaiusercontent.com",
    ),
    "Claude / Anthropic": (
        "claude.ai",
        "claude.com",
        "anthropic.com",
        "claudeusercontent.com",
    ),
    "GitHub": ("github.com", "githubusercontent.com", "githubassets.com", "github.io"),
    "YouTube": ("youtube.com", "youtu.be", "googlevideo.com", "ytimg.com"),
    "Google": (
        "google.com",
        "googleapis.com",
        "gstatic.com",
        "googleusercontent.com",
        "gvt1.com",
    ),
    "Apple": ("apple.com", "icloud.com", "mzstatic.com"),
    "Microsoft": ("microsoft.com", "windows.net", "live.com", "office.com", "sfx.ms"),
    "Magpie": ("usemagpie.ai",),
}
SERVICE_NAMES = {
    domain: name for name, domains in DOMAINS.items() for domain in domains
}


@lru_cache(maxsize=4096)
def service_for(host):
    domain = host.rstrip(".").lower()
    if not domain or ":" in domain or domain.replace(".", "").isdigit():
        return "IP 或未记录域名"
    while domain:
        if domain in SERVICE_NAMES:
            return SERVICE_NAMES[domain]
        domain = domain.partition(".")[2]
    return "其他域名"

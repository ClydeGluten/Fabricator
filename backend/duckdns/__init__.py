"""DuckDNS dynamic DNS integration for Fabricator."""
from .routes import duckdns_bp
from . import service

__all__ = ["duckdns_bp", "service"]

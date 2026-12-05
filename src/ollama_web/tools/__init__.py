"""Tool package for ollama-web."""

from .fetch import search_and_fetch
from .helper.image import resize_image
from .helper.pdf import extract_pdf_page, extract_pdf_text
from .registry import ToolRegistry, all_tool_callables, default_registry
from .scrape import scrape_url
from .search import web_search

__all__ = [
    "search_and_fetch",
    "resize_image",
    "extract_pdf_text",
    "extract_pdf_page",
    "ToolRegistry",
    "all_tool_callables",
    "default_registry",
    "scrape_url",
    "web_search",
]

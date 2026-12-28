"""Startup banner for Igris."""

from __future__ import annotations

_TAGLINE = "Personal AI, On Personal Devices"


def print_banner(quiet: bool = False) -> None:
    """Print the Igris startup banner, unless quiet mode is enabled."""
    if quiet:
        return
    try:
        from rich.console import Console

        console = Console()
        console.print("Igris", style="bold bright_blue", highlight=False)
        console.print(_TAGLINE, style="cyan", highlight=False)
        console.print()
    except ImportError:
        print("Igris")
        print(_TAGLINE)
        print()

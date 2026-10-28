"""Colour schemes. One palette per scheme; the full-screen app turns each into a Textual theme and the web dashboard
into CSS variables, so a scheme looks the same in both. Every text colour is checked against its background for
readability in the tests (WCAG contrast), so adding a scheme here can't produce unreadable text."""
from __future__ import annotations

# bg: window, panel: side panels and bars, surface: inputs and tables, fg: text, dim: secondary text,
# accent: highlights, ok / warn / bad: status colours, border: lines
SCHEMES: dict[str, dict] = {
    "midnight": dict(dark=True, bg="#0f1419", panel="#161c24", surface="#1b232d", fg="#d7dde4", dim="#8a97a8",
                     accent="#4fc3f7", ok="#7bd88f", warn="#ffcc66", bad="#ff7b7b", border="#2a3441"),
    "daylight": dict(dark=False, bg="#fafafa", panel="#eef1f5", surface="#e4e9ef", fg="#1f2933", dim="#566372",
                     accent="#0b5cad", ok="#17692f", warn="#8a5a00", bad="#b42323", border="#c5cdd6"),
    "nord": dict(dark=True, bg="#2e3440", panel="#3b4252", surface="#434c5e", fg="#eceff4", dim="#b4bed2",
                 accent="#93c6d4", ok="#adc599", warn="#ebcb8b", bad="#eaaeb4", border="#5a647a"),
    "dracula": dict(dark=True, bg="#282a36", panel="#303241", surface="#393b4d", fg="#f8f8f2", dim="#a9b0d4",
                    accent="#be95f9", ok="#50fa7b", warn="#f1fa8c", bad="#ff8383", border="#4a4d63"),
    "gruvbox": dict(dark=True, bg="#282828", panel="#32302f", surface="#3c3836", fg="#ebdbb2", dim="#b1a18c",
                    accent="#fabd2f", ok="#b8bb26", warn="#fe811c", bad="#fc7f70", border="#504945"),
    "solarized": dict(dark=False, bg="#fdf6e3", panel="#eee8d5", surface="#e4dcc3", fg="#3d4f56", dim="#516367",
                      accent="#17629c", ok="#576600", warn="#7b5a00", bad="#b7261e", border="#cfc7ab"),
    "contrast": dict(dark=True, bg="#000000", panel="#0a0a0a", surface="#141414", fg="#ffffff", dim="#c2c2c2",
                     accent="#00e5ff", ok="#00ff7f", warn="#ffd600", bad="#ff7676", border="#8a8a8a"),
}
THEMES = tuple(SCHEMES)
DEFAULT_THEME = "midnight"
TEXT_ROLES = ("fg", "dim", "accent", "ok", "warn", "bad")       # drawn as text on bg / panel / surface


def parse_theme(value) -> str:
    text = ("" if value is None else str(value)).strip().lower()
    if not text:
        return DEFAULT_THEME
    if text in SCHEMES:
        return text
    raise ValueError(f"colour scheme must be one of: {', '.join(THEMES)}")


# Plain colour words used in styles all over the app -> the role they play in a scheme
WORD_ROLE = {"cyan": "accent", "magenta": "accent", "yellow": "warn", "red": "bad", "green": "ok", "white": "fg",
             "grey50": "dim", "grey37": "border"}


def color(theme: str, role: str) -> str:
    """The #rrggbb of a role (fg, dim, accent, ok, warn, bad, bg, panel, surface, border) in a scheme."""
    return SCHEMES[parse_theme(theme)][role]


def paint(theme: str, style: str) -> str:
    """A Rich style written with plain colour words ('bold yellow', 'red dim') in the scheme's own colours, so the
    same words look right on a dark and on a light scheme. Words that aren't colours (bold, dim, italic) are kept."""
    scheme = SCHEMES[parse_theme(theme)]
    return " ".join(scheme[WORD_ROLE[w]] if w in WORD_ROLE else w for w in style.split())


def _lum(hex_color: str) -> float:
    r, g, b = (int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5))

    def lin(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def contrast(a: str, b: str) -> float:
    """WCAG contrast ratio of two #rrggbb colours: 1 (identical) .. 21 (black on white)."""
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def css_variables(name: str) -> str:
    """The scheme as CSS custom properties (the web dashboard)."""
    s = SCHEMES[parse_theme(name)]
    return "".join(f"--{k}:{v};" for k, v in s.items() if k != "dark") + f"color-scheme:{'dark' if s['dark'] else 'light'};"
# Updated 2026-10-28

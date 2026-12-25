#!/usr/bin/env python3
"""Draws the banners the bot posts, in the style of logo.svg, into lanbot/banners/.

Only needed after changing a banner; the finished PNGs are in the repo. Needs
rsvg-convert (librsvg) and the font Adwaita Sans.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from xml.sax.saxutils import escape

OUT = Path(__file__).resolve().parent.parent / "lanbot" / "banners"

# Icons are drawn around 0,0, about 200 units wide. Strokes use the gradient.
CONTROLLER = """
  <path fill="url(#accent)" stroke="none" fill-rule="evenodd" d="
    M-50 -66 H50 C86 -66 105 -46 112 -13 L121 30 C126 57 106 70 89 57 L62 36 H-62 L-89 57
    C-106 70 -126 57 -121 30 L-112 -13 C-105 -46 -86 -66 -50 -66 Z"/>
  <g stroke="#14151F" stroke-width="15"><path d="M-78 -16 H-32 M-55 -39 V7"/></g>
  <g fill="#14151F" stroke="none"><circle cx="42" cy="-28" r="12"/><circle cx="72" cy="-3" r="12"/></g>"""

ICONS = {
    "bulb": """
  <path d="M-32 44 C-32 20 -66 6 -66 -36 A66 66 0 0 1 66 -36 C66 6 32 20 32 44 Z"/>
  <path d="M-28 72 H28 M-14 98 H14"/>
  <path stroke-opacity="0.55" d="M0 -132 V-126 M-94 -94 L-90 -90 M94 -94 L90 -90 M-126 -30 H-120 M126 -30 H120"/>""",
    "calendar": """
  <rect x="-94" y="-78" width="188" height="172" rx="38"/>
  <path d="M-44 -102 V-62 M44 -102 V-62"/>
  <path stroke-opacity="0.5" d="M-94 -32 H94"/>
  <path d="M-38 30 L-10 56 L42 4"/>""",
    "stopwatch": """
  <circle cx="0" cy="14" r="82"/>
  <path d="M-24 -104 H24 M0 -104 V-70 M66 -66 L76 -76"/>
  <path d="M0 14 V-30 M0 14 L28 32"/>""",
    "controller": CONTROLLER,
    "monitor": """
  <rect x="-112" y="-88" width="224" height="146" rx="28"/>
  <path d="M0 60 V92 M-50 96 H50"/>
  <path fill="url(#accent)" stroke-width="10" d="M-22 -48 L36 -15 L-22 18 Z"/>""",
    "trophy": """
  <path d="M-56 -90 H56 V-26 C56 14 32 36 0 36 C-32 36 -56 14 -56 -26 Z"/>
  <path stroke-opacity="0.6" d="M-58 -66 H-100 C-100 -26 -84 -6 -52 -4 M58 -66 H100 C100 -26 84 -6 52 -4"/>
  <path d="M0 38 V84 M-46 92 H46"/>""",
}

CONFETTI = """
  <g stroke-width="9" stroke-linecap="round">
    <path stroke="#C084FC" d="M742 58 l16 12 M1106 128 l8 18 M906 344 l18 -8"/>
    <path stroke="#818CF8" d="M964 52 l-6 18 M1040 312 l16 10 M664 338 l-14 12"/>
    <path stroke="#22D3EE" d="M852 86 l18 -6 M1142 246 l-16 8 M1058 62 l14 12"/>
  </g>
  <g>
    <circle cx="806" cy="42" r="6" fill="#22D3EE"/><circle cx="1012" cy="110" r="7" fill="#C084FC"/>
    <circle cx="1128" cy="340" r="6" fill="#C084FC"/><circle cx="780" cy="354" r="7" fill="#22D3EE"/>
    <circle cx="1088" cy="206" r="6" fill="#818CF8"/>
  </g>"""

# name: (icon, title, subtitle, confetti). Discord shows banners small: few, big words.
BANNERS = {
    "suggest": ("bulb", "Suggest games", "Then vote on everyone's picks", False),
    "planning": ("calendar", "Planning time", "The game pool is filled", False),
    "ready": ("stopwatch", "Get ready", "The LAN is about to start", False),
    "welcome": ("controller", "Welcome!", "The LAN is on. Have fun!", True),
    "game": ("monitor", "Game on!", "The next game starts now", False),
    "ended": ("trophy", "GG!", "Thanks for playing", True),
}


def svg(icon: str, title: str, subtitle: str, confetti: bool) -> str:
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 400" width="1200" height="400">
  <defs>
    <radialGradient id="bg" cx="18%" cy="30%" r="95%">
      <stop offset="0" stop-color="#2A2A48"/><stop offset="0.55" stop-color="#14151F"/>
      <stop offset="1" stop-color="#0B0B12"/>
    </radialGradient>
    <linearGradient id="accent" x1="-100" y1="-100" x2="100" y2="100" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="#C084FC"/><stop offset="0.5" stop-color="#818CF8"/>
      <stop offset="1" stop-color="#22D3EE"/>
    </linearGradient>
    <linearGradient id="line" x1="0" x2="1">
      <stop offset="0" stop-color="#C084FC"/><stop offset="0.5" stop-color="#818CF8"/>
      <stop offset="1" stop-color="#22D3EE"/>
    </linearGradient>
    <filter id="glow" x="-60%" y="-60%" width="220%" height="220%"><feGaussianBlur stdDeviation="42"/></filter>
  </defs>
  <rect width="1200" height="400" fill="url(#bg)"/>
  <rect y="390" width="1200" height="10" fill="url(#line)"/>
  {CONFETTI if confetti else ""}
  <g transform="translate(215 196)">
    <circle r="105" fill="url(#accent)" opacity="0.35" filter="url(#glow)"/>
    <g fill="none" stroke="url(#accent)" stroke-width="20" stroke-linecap="round" stroke-linejoin="round">{ICONS[icon]}
    </g>
  </g>
  <g font-family="Adwaita Sans">
    <text x="400" y="208" font-size="104" font-weight="800" letter-spacing="-3" fill="#FFFFFF">{escape(title)}</text>
    <text x="405" y="276" font-size="46" font-weight="500" fill="#B9BCE0">{escape(subtitle)}</text>
  </g>
</svg>
"""


def main() -> None:
    OUT.mkdir(exist_ok=True)
    for name, banner in BANNERS.items():
        subprocess.run(
            ["rsvg-convert", "-o", str(OUT / f"{name}.png")], input=svg(*banner).encode(), check=True
        )


if __name__ == "__main__":
    main()

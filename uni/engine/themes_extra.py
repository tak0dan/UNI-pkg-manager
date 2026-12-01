# SPDX-License-Identifier: GPL-3.0-or-later
"""Themes added by hand (themes.py is generated). "opacity" below 100 makes the window see-through.

The five "Site" themes use the palettes of the Sunshine OS website. Rosé Pine and Gruvbox use
the published colour values of those palettes (rosepinetheme.com; morhetz/gruvbox).
"""


def T(id, label, bg, surface, primary, text, accent, opacity=100, source=""):
    return {"id": id, "label": label, "bg": bg, "surface": surface, "primary": primary, "secondary": text, "accent": accent,
            "opacity": opacity, "source": source}


def W(skin, label, bg, surface, primary, text, accent, radius, about):
    """A "world": a palette plus a skin (background art, shapes and fonts, drawn by skins.py)."""
    return {**T("world-" + skin, label, bg, surface, primary, text, accent, source=about), "skin": skin, "radius": radius}


# Unofficial and only inspired by what they are named after. The art is original (see skins.py).
WORLDS = [
    W("cyberpunk", "Cyberpunk", "#0a0a12", "#15151f", "#fcee0a", "#e6f7ff", "#00a8b8", 0, "Inspired by Cyberpunk 2077"),
    W("witcher", "Monster Hunter's Journal", "#14100c", "#221b14", "#c9a45c", "#e6d8b8", "#8e1f1f", 2, "Inspired by The Witcher 3"),
    W("hob", "Overgrown Machine", "#0f2a2c", "#17393a", "#ffad5c", "#eaf4e2", "#2f9c88", 18, "Inspired by Hob"),
    W("it-takes-two", "Two of Us", "#1a0f0b", "#2c1b13", "#ffb45c", "#fdf1de", "#b8341f", 16, "Inspired by It Takes Two"),
    W("plast", "Scout Camp", "#10241b", "#193226", "#f5cf47", "#eef3e2", "#4f8a5b", 10, "Inspired by Plast, the Ukrainian scouts"),
    W("linkin-park", "Hybrid Noise", "#111111", "#1b1b1b", "#ff3b4e", "#ece8e0", "#c8102e", 0, "Inspired by Linkin Park"),
    W("arch", "Arch", "#0b1016", "#131b24", "#1793d1", "#d8e1e8", "#1793d1", 4, "Inspired by Arch Linux"),
    W("sunshine-os", "Sunshine OS", "#0e0a1a", "#1a1329", "#ffb12e", "#f3e6d0", "#d9531e", 18, "Inspired by Sunshine OS"),
    W("endeavouros", "Voyager", "#100d1c", "#1b1730", "#c9a2ff", "#e8e4f5", "#7f3fbf", 14, "Inspired by EndeavourOS"),
    W("minecraft", "Block World", "#1e1a17", "#3c3c3c", "#ffff55", "#ffffff", "#3c8527", 0, "Inspired by Minecraft"),
    W("valheim", "Northern Saga", "#10181a", "#1c2524", "#e8b04a", "#e2d8c2", "#7a8f6a", 3, "Inspired by Valheim"),
    W("outward", "Wanderer's Pack", "#11151c", "#1b212c", "#d9a85a", "#efe5cf", "#8a6a3a", 2, "Inspired by Outward"),
]


THEMES = [
    T("midnight", "Midnight (translucent)", "#060a18", "#0b1226", "#f3c55a", "#e8dfc4", "#4a68c8", 82, "Sunshine OS website"),
    T("site-sunrise", "Sunrise", "#0e0a1a", "#151024", "#ffb12e", "#f3e6d0", "#d9531e", source="Sunshine OS website"),
    T("site-noon", "Noon", "#f4eedd", "#fbf7ea", "#c96a00", "#241a0c", "#a8500a", source="Sunshine OS website"),
    T("site-ember", "Ember", "#120a08", "#1b0f0b", "#ff6a2b", "#f4dccf", "#a8300f", source="Sunshine OS website"),
    T("site-dusk", "Evening", "#150e28", "#1d1536", "#ff8fa3", "#f0dcea", "#8f4fa8", source="Sunshine OS website"),
    T("rose-pine", "Rosé Pine", "#191724", "#1f1d2e", "#ebbcba", "#e0def4", "#c4a7e7", source="Rosé Pine"),
    T("rose-pine-moon", "Rosé Pine Moon", "#232136", "#2a273f", "#ea9a97", "#e0def4", "#c4a7e7", source="Rosé Pine"),
    T("rose-pine-dawn", "Rosé Pine Dawn", "#faf4ed", "#fffaf3", "#b4637a", "#464261", "#907aa9", source="Rosé Pine"),
    T("gruvbox-dark", "Gruvbox Dark", "#282828", "#3c3836", "#fabd2f", "#ebdbb2", "#d65d0e", source="Gruvbox"),
    T("gruvbox-light", "Gruvbox Light", "#fbf1c7", "#f2e5bc", "#af3a03", "#3c3836", "#b57614", source="Gruvbox"),
]

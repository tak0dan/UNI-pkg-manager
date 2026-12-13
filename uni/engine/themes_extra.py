# SPDX-License-Identifier: GPL-3.0-or-later
"""Themes added by hand (themes.py is generated). "opacity" below 100 makes the window see-through;
worlds are always opaque: their backdrop is the picture.

The five "Site" themes use the palettes of the Sunshine OS website. Rosé Pine and Gruvbox use
the published colour values of those palettes (rosepinetheme.com; morhetz/gruvbox).
"""


def T(id, label, bg, surface, primary, text, accent, opacity=100, source=""):
    return {"id": id, "label": label, "bg": bg, "surface": surface, "primary": primary, "secondary": text, "accent": accent,
            "opacity": opacity, "source": source}


def W(skin, label, bg, surface, primary, text, accent, radius, about, opacity=100):
    """A "world": a palette plus a skin (background art, shapes and fonts, drawn by skins.py)."""
    return {**T("world-" + skin, label, bg, surface, primary, text, accent, opacity, source=about),
            "skin": skin, "radius": radius}


# Unofficial and only inspired by what they are named after. The store's skins.py draws or paints each backdrop.
# The palettes of worlds with a supplied wallpaper are derived from that picture (OKLCH, WCAG contrast).
WORLDS = [
    W("cyberpunk", "Cyberpunk 2077", "#0e100f", "#171918", "#ff7b77", "#d4b2ae", "#00aabb", 0,
      "Cyberpunk 2077: Night City, the Relic, chrome and neon. Unofficial fan styling."),
    W("witcher", "The Witcher 3: Bestiary", "#14100c", "#221b14", "#c9a45c", "#e6d8b8", "#8e1f1f", 2,
      "The Witcher 3: Wolf School medallion, silver sword, potions and a monster-hunter's journal. Unofficial fan styling."),
    W("hob", "Hob: The Old World", "#0f2a2c", "#17393a", "#ffad5c", "#eaf4e2", "#2f9c88", 18,
      "Hob: the Old World, its ancient machinery, green wilds and glowing energy. Unofficial fan styling."),
    W("new-world", "New World: Aeternum", "#10130d", "#1a1d15", "#d8b86e", "#ebe7d7", "#79945a", 4,
      "New World: Aeternum, overgrown ruins, deep forest, weathered stone and warm expedition brass. Unofficial fan styling."),
    W("it-takes-two", "It Takes Two", "#120e0e", "#1b1717", "#f18562", "#d2b2a8", "#ad403f", 16,
      "It Takes Two: Cody's hammer, May's nails, the toolbox and handmade co-op worlds. Unofficial fan styling."),
    W("plast", "Scout Camp", "#10241b", "#193226", "#f5cf47", "#eef3e2", "#4f8a5b", 10, "Inspired by Plast, the Ukrainian scouts"),
    W("linkin-park", "Hybrid Noise", "#111111", "#1b1b1b", "#ff3b4e", "#ece8e0", "#c8102e", 0, "Inspired by Linkin Park"),
    W("arch", "Arch Linux", "#0f0f10", "#181819", "#76aac7", "#a0bdce", "#aa433f", 4,
      "Arch Linux: pacman output, package keys, tiling and the official blue palette. Unofficial fan styling."),
    W("sunshine-os", "Sunshine OS", "#100b20", "#211a35", "#ffbd51", "#f6e8ce", "#c25c35", 18,
      "Sunshine OS: the gold sun sigil, starfield and flowing orbit lines from its wallpaper."),
    W("endeavouros", "EndeavourOS", "#100d1c", "#1b1730", "#c9a2ff", "#eeeaf8", "#7f3fbf", 14,
      "EndeavourOS: the EOS compass, discovery and its violet-blue-red identity. Unofficial fan styling."),
    W("minecraft", "Minecraft", "#1e1a17", "#30302f", "#ffff55", "#ffffff", "#3c8527", 0,
      "Minecraft: diamond pickaxe, golden apple, grass blocks and diamond ore. Unofficial fan styling."),
    W("valheim", "Valheim: Vegvisir", "#110f0e", "#1a1817", "#86a2e8", "#aebad5", "#f18143", 3,
      "Valheim: Vegvisir, iron shield, longship timber and the northern aurora. Unofficial fan styling."),
    W("outward", "Outward: Adventurer's Pack", "#100f0f", "#191818", "#eb8b46", "#d0b4a3", "#f3b859", 2,
      "Outward: the adventurer's backpack, survival kit, potions and equipment slots. Unofficial fan styling."),
    W("abstract-flower", "Abstract Flower", "#10191c", "#1c2a2d", "#f17847", "#f4e8d5", "#83b1b8", 18,
      "Sculptural silk petals in coral, ivory and blue-green, from the supplied Abstract Flower wallpaper."),
    W("space-nebula", "Space Nebula · Rosé Pine Moon", "#232136", "#2a273f", "#ea9a97", "#e0def4", "#c4a7e7", 16,
      "The supplied Rosé Pine Moon nebula wallpaper: astronaut, rose clouds and cool starfield."),
    W("desert", "Desert Planet", "#251b25", "#352632", "#ffb768", "#f2dfd3", "#ed7052", 8,
      "The supplied desert wallpaper: ember dunes, a bright horizon and ringed planets."),
    W("desert-duality", "Desert Duality", "#202431", "#2b3040", "#ff7657", "#e8e5ee", "#94c9d8", 8,
      "The supplied Desert Duality wallpaper: cool ash plains split by molten orange ridges."),
    W("lofi-kohana", "Lofi Kohana", "#110f0f", "#1a1818", "#f18943", "#d0b4a3", "#6461b0", 16,
      "The supplied Lofi Kohana wallpaper: a late study session by lamp light under a violet dusk."),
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

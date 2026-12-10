# Credits

Hunt Desk includes work from these projects. Thank you to their authors.

## Colour themes

The colour themes in Settings → Appearance use these projects' palettes. A few colours are a
shade stronger than the originals so text stays easy to read; each one is marked in
`huntdesk/static/themes.css`.

| Theme | Project | Licence |
|---|---|---|
| Catppuccin (Latte, Frappé, Macchiato, Mocha) | [catppuccin/catppuccin](https://github.com/catppuccin/catppuccin) | MIT |
| Rosé Pine (Main, Moon, Dawn) | [rose-pine](https://github.com/rose-pine/rose-pine-theme) | MIT |
| Nord | [nordtheme/nord](https://github.com/nordtheme/nord) | MIT |
| Gruvbox | [morhetz/gruvbox](https://github.com/morhetz/gruvbox) | MIT |
| Tokyo Night (Night, Storm, Day) | [folke/tokyonight.nvim](https://github.com/folke/tokyonight.nvim) | Apache-2.0 |
| Kanagawa (Wave, Dragon, Lotus) | [rebelot/kanagawa.nvim](https://github.com/rebelot/kanagawa.nvim) | MIT |
| Everforest | [sainnhe/everforest](https://github.com/sainnhe/everforest) | MIT |
| Dracula and Alucard | [dracula/dracula-theme](https://github.com/dracula/dracula-theme) | MIT |
| Solarized | [altercation/solarized](https://github.com/altercation/solarized) | MIT |

## Map

The globe in the Ink look uses country outlines from
[Natural Earth](https://www.naturalearthdata.com), which are in the public domain.

## Libraries

Hunt Desk is built on open-source Python libraries, installed alongside it rather than copied
into it; `pyproject.toml` lists them. Most use the MIT, BSD, or Apache-2.0 licences. A few use
the LGPL, unchanged: py7zr and its compression helpers (pybcj, pyppmd, inflate64, and
multivolumefile), which make the `.7z` packages, and pySigma, which checks Sigma rules.

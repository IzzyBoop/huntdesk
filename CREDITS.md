# Credits

Hunt Desk includes work from these projects. Thank you to their authors.

## Fonts

Hunt Desk ships these fonts in `huntdesk/static/ink/fonts`, so nothing is loaded from another
site. All three use the [SIL Open Font License](https://openfontlicense.org); each licence is
in that folder.

| Font | Used for | Project |
|---|---|---|
| Fraunces | Page titles and headings | [undercasetype/Fraunces](https://github.com/undercasetype/Fraunces) |
| Space Grotesk | Everything else you read | [floriankarsten/space-grotesk](https://github.com/floriankarsten/space-grotesk) |
| Space Mono | Code, indicators, and numbers | [googlefonts/spacemono](https://github.com/googlefonts/spacemono) |

## Map

The design package Hunt Desk uses (`huntdesk/static/ink`) includes country outlines from
[Natural Earth](https://www.naturalearthdata.com), which are in the public domain. Hunt Desk
doesn't draw them.

## Libraries

Hunt Desk is built on open-source Python libraries, installed alongside it rather than copied
into it; `pyproject.toml` lists them. Most use the MIT, BSD, or Apache-2.0 licences. A few use
the LGPL, unchanged: py7zr and its compression helpers (pybcj, pyppmd, inflate64, and
multivolumefile), which make the `.7z` packages, and pySigma, which checks Sigma rules.

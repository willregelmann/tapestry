# Tapestry logo

A tapestry hanging from its rod, shaped like a T. The bright thread is the memory that comes to mind; the shorter threads are the ones that fade.

## Which file

| For | Use |
|---|---|
| Most places, light background | `svg/tapestry-horizontal-color.svg` |
| Dark background | `svg/tapestry-horizontal-color-on-dark.svg` |
| Narrow or square spaces | `svg/tapestry-stacked-*.svg` |
| Where the name is already nearby | `svg/tapestry-symbol-*.svg` |
| Profile pictures (GitHub, Slack) | `png/tapestry-avatar.png` |
| One-colour printing, engraving, stamps | any `-green`, `-black` or `-white` file |
| Browser tabs and home screens | `web/`, with the tags in `web/head.html` |
| Print | `pdf/` (vector, but RGB: ask the printer to convert) |

`png/` has the same files at 1024 or 1600 px wide, with transparent backgrounds except the app icon and avatar.
`board.html` shows the logo on mockups.

## Space and size

- Keep clear space around the logo equal to twice the thickness of the rod. The files include less than that.
- Smallest sizes: horizontal 120 px or 30 mm wide, stacked 80 px or 22 mm wide, symbol 32 px or 9 mm.
- Below 32 px use `web/favicon.svg`. It is drawn separately, with three square-ended threads instead of five round ones, so it stays clear at 16 px.

## Colour

The colours and type are shared with Front Desk, so the two look related. The icons differ on purpose: Front Desk's tile is
green and Tapestry's is brass, so they can't be mistaken for each other in neighbouring tabs.

| Name | HEX | RGB | CMYK (approximate) | Use |
|---|---|---|---|---|
| Bottle green | `#12463B` | 18 70 59 | 74 0 16 73 | Rod, threads and name; everything on an icon |
| Brass | `#C08216` | 192 130 22 | 0 32 89 25 | The bright thread, on light backgrounds |
| Light brass | `#E5A93C` | 229 169 60 | 0 26 74 10 | The bright thread on near-black; icon tiles |
| White | `#FFFFFF` | 255 255 255 | 0 0 0 0 | Rod, threads and name on dark |

Brass is for the one thread, not for text: on white its contrast is about 3.3:1, too low for small type. CMYK values
are calculated, not proofed.

## Type

The name is set in Figtree SemiBold and converted to outlines, so nothing needs the font installed. Figtree is free to
use under the SIL Open Font License (`Figtree-OFL.txt`).

## Please don't

- Retype the name, or change the size or position of the symbol beside it.
- Colour more than one thread, or a different one. On the brass icons every thread is green.
- Stretch, rotate, outline or add shadows or gradients.
- Use the light-background colours on dark, or the other way round.

## Changing it

`build.py` holds the shapes and colours and regenerates every logo file except `board.html`; the command is at its top. The
memory viewer (`src/tapestry/viewer.html`) has its own copy of the horizontal logo and the browser icon inline, so change
those by hand.

No trademark search has been done.

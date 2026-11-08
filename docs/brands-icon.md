# HACS icon

HACS (and the Home Assistant config flow) do not read icons from the
integration's own repository — they pull domain icons from the
[home-assistant/brands](https://github.com/home-assistant/brands)
repository. Until the brand lands there, the store entry shows the
default puzzle glyph.

To get the icon working in HACS:

1. Fork `home-assistant/brands`.
2. Create the directory `custom_integrations/alta_control/` and drop in
   the files from this repo's `assets/brands/`:

   | file | size | content |
   |------|------|---------|
   | `icon.png` | 256x256 | square mark |
   | `icon@2x.png` | 512x512 | large variant |
   | `logo.png` | 512x256 | horizontal lock-up, transparent sides |
   | `dark_logo.png` | 512x256 | dark-theme variant |

   The [brands validator](https://github.com/home-assistant/brands#validation)
   checks dimensions and PNG integrity on the PR.
3. Open the PR titled `Add alta_control brand`. Once merged, the icon
   shows up in HACS and in the config flow automatically — no release
   needed on this side.

The `assets/brands/` copies here are kept in sync so the PR files always
ship from the same commit as the code.

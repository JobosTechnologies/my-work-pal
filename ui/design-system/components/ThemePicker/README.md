# ThemePicker

The theme picker lets each user choose how My Work Pal looks, under Settings > Appearance.

It is a radio group of six options: Match my device, Dark, Light, Midnight, Sand and High contrast. Each option shows a small swatch drawn in that theme's own tokens (ink, amber, teal, a card), so the user sees the theme before choosing it.

How it works:

- Choosing an option sets `data-theme` on `<html>` right away. No reload, no Save button.
- Match my device follows `prefers-color-scheme`: Dark when the device is dark, Light otherwise. Listen for changes so the app flips when the device does.
- Save the choice to the user's account so it follows them across devices. Keep a copy in local storage and apply it before first paint, so the page never flashes the wrong theme.
- New accounts start on Match my device.
- If the device asks for more contrast (`prefers-contrast: more`), show High contrast first in the list.

The consumer provides storage of the choice and the code that applies it at startup.

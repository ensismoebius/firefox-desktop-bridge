# A key for the list of tabs

`fxctl pick` opens the list with the program you have (fuzzel, rofi, wofi, tofi, bemenu or dmenu).

| Desktop | Line |
|---|---|
| niri | `Mod+G { spawn "fxctl" "pick"; }` |
| Sway, i3 | `bindsym $mod+g exec fxctl pick` |
| Hyprland (`hyprland.conf`) | `bind = SUPER, G, exec, fxctl pick` |
| Hyprland (`hyprland.lua`) | `hl.bind("SUPER + G", hl.dsp.exec_cmd("fxctl pick"))` |
| KDE, GNOME | in the keyboard settings, a custom shortcut that runs `fxctl pick` |

If the desktop does not find it, write the whole path: `~/.local/bin/fxctl`.

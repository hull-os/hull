#!/bin/sh
# obs-screen-picker — xdg-desktop-portal-hyprland's picker (screencopy:custom_picker_binary in ~/.config/hypr/xdph.conf).
# When obs-ctl is starting OBS it leaves $XDG_RUNTIME_DIR/obs-ctl.autopick (valid 20 s): answer at once with the whole
# focused monitor, restore token allowed ("r"), so OBS records the screen with no dialog and keeps the choice.
# Any other screen share (a browser, a call) gets the normal picker.
#
# tier: do
# run-by: xdg-desktop-portal-hyprland
# see: docs/obs.md
PATH=/run/current-system/sw/bin:$PATH
flag="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/obs-ctl.autopick"
# A window source (obs_add_window_source): obs-ctl leaves the window's class or title in obs-ctl.window. The portal
# lists every window in XDPH_WINDOW_SHARING_LIST ("<id>[HC>]<class>[HT>]<title>[HE>]…[HA>]"); the picker answers with
# the id of the first match (the format is hyprland-share-picker's formatSelection: "[SELECTION]r/window:<id>").
winfile="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/obs-ctl.window"
if [ -e "$flag" ] && [ $(( $(date +%s) - $(stat -c %Y "$flag") )) -lt 20 ]; then
  rm -f "$flag"
  if [ -s "$winfile" ]; then
    match=$(cat "$winfile")
    id=$(printf '%s' "${XDPH_WINDOW_SHARING_LIST:-}" | @awk@ -v m="$match" 'BEGIN { RS = "\\[HA>\\]" }
      { e = $0; gsub(/\n/, "", e); if (e == "") next
        split(e, a, "\\[HC>\\]"); id = a[1]
        split(a[2], b, "\\[HT>\\]"); cls = b[1]; ttl = b[2]; sub(/\[HE>\].*/, "", ttl)
        if (index(tolower(cls " " ttl), tolower(m))) { print id; exit } }')
    # Debug log (what the portal offered and what was answered): $XDG_RUNTIME_DIR/obs-picker.log
    {
      echo "$(date '+%H:%M:%S') match=$match id=${id:-none}"
      printf '%s' "${XDPH_WINDOW_SHARING_LIST:-}" | tr '\n' ' '; echo
    } >> "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/obs-picker.log"
    if [ -n "$id" ]; then
      echo "[SELECTION]r/window:$id"
      exit 0
    fi
  fi
  mon=$(@hyprctl@ monitors -j | @jq@ -r 'map(select(.focused))[0].name // .[0].name')
  if [ -n "$mon" ]; then
    echo "[SELECTION]r/screen:$mon"
    exit 0
  fi
fi
exec @picker@ "$@"

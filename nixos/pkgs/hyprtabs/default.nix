{ lib, hyprland, hyprlandPlugins, pango, cairo, meson, ninja, pkg-config }:
hyprlandPlugins.mkHyprlandPlugin {
  pluginName = "hyprtabs";
  version = "0.1";
  src = ./.;
  nativeBuildInputs = [ meson ninja pkg-config ];
  buildInputs = [ pango cairo ];
  dontUseCmakeConfigure = true;
  meta = {
    description = "Trapezoid (Chrome-style) tabs for Hyprland groups";
    license = lib.licenses.bsd3;
    platforms = lib.platforms.linux;
  };
}

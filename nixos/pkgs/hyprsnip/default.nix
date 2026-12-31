{ lib, hyprlandPlugins, meson, ninja, pkg-config }:
hyprlandPlugins.mkHyprlandPlugin {
  pluginName = "hyprsnip";
  version = "0.1";
  src = ./.;
  nativeBuildInputs = [ meson ninja pkg-config ];
  dontUseCmakeConfigure = true;
  meta = {
    description = "Right-drag anywhere to snip a screen region";
    license = lib.licenses.bsd3;
    platforms = lib.platforms.linux;
  };
}

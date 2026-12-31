# glasshost — a window for a web front end with a TRANSPARENT background (docs/glasshost.md): a GTK 4 window with a
# WebKit 6 view, the bar's and screenhost's stack. Tauri's GTK 3 window cannot paint a transparent page on this machine,
# so a "glass" app (tokens [glass]) runs its unchanged front end here: a shim gives the page Tauri's invoke / listen, and
# the app's commands go to a long-running bridge process (e.g. `settings-core --serve`).
#   glasshost (--bundle DIR | --url URL) [--bridge "CMD"] [--title T] [--class C] [--size WxH] [--sock NAME] [--start VALUE] [--start-cmd N] [--start-json] [--event N]
# tier: apply
# touches: nothing
# run-by: the app's launcher (e.g. `settings`)
# see: docs/glasshost.md
{ lib, runCommand, makeWrapper, python3, gtk4, glib, pango, gdk-pixbuf, graphene, harfbuzz, gobject-introspection, webkitgtk_6_0, libsoup_3, gst_all_1, pipewire }:

let
  py = python3.withPackages (p: [ p.pygobject3 ]);
  typelibs = lib.makeSearchPath "lib/girepository-1.0" [ gtk4 glib.out pango.out gdk-pixbuf graphene harfbuzz gobject-introspection webkitgtk_6_0 libsoup_3 ];
  # GStreamer plugins for <video>/<audio>: without an audio sink (autoaudiosink → pipewire/pulse) WebKit's web process
  # ABORTS in createAudioSink the moment a page makes a media element (Studio crashed on a project with footage).
  gstPlugins = lib.makeSearchPath "lib/gstreamer-1.0" (with gst_all_1; [ gstreamer.out gst-plugins-base gst-plugins-good gst-plugins-bad gst-libav pipewire ]);
in
runCommand "glasshost" { nativeBuildInputs = [ makeWrapper ]; meta.mainProgram = "glasshost"; } ''
  mkdir -p $out/lib/glasshost $out/bin
  cp ${./glasshost.py} $out/lib/glasshost/glasshost.py
  # GPU buffers ON (unlike screenhost/bar): with the shared-memory path a transparent page is painted twice as bright in
  # the parts that repaint (every hover) as in the rest, so opacity flickers (docs/glasshost.md → Hover flicker).
  makeWrapper ${py}/bin/python3 $out/bin/glasshost --add-flags "$out/lib/glasshost/glasshost.py" \
    --prefix GI_TYPELIB_PATH : ${typelibs} \
    --prefix GST_PLUGIN_SYSTEM_PATH_1_0 : ${gstPlugins} \
    --set-default WEBKIT_DISABLE_DMABUF_RENDERER 0
''

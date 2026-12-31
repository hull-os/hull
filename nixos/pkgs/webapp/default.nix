# webapp — a hosted web page as its own desktop app, in a plain window (no browser frame)
# A GTK 4 window with a WebKit view, its own window class, cookies / storage kept in ~/.local/share/webapp/<class>. Links to other hosts open in the
# default browser; an offline page with a retry button when the site can't be reached.
#   webapp --url URL --class NAME [--name TITLE] [--glass] [--debug]
# The apps are an argument (the `hull.webApps` option; the owner's are in hosts/chris-desktop.nix), each
#   { cls = "docs"; name = "Docs"; url = "https://…"; comment = "…"; glass = true; }
# Add an app: one entry there (a command + a start-menu entry), an icon icons/<cls>.svg, a favourites line and a
# title_map name (docs/apps.md → Web apps).
# tier: show
# see: docs/apps.md → Web apps
{ apps ? [ ], lib, runCommand, makeWrapper, makeDesktopItem, python3, gtk4, glib, pango, gdk-pixbuf, graphene, harfbuzz, gobject-introspection, webkitgtk_6_0, libsoup_3, glib-networking, gst_all_1 }:

let
  # video and audio in pages
  gstPlugins = lib.makeSearchPath "lib/gstreamer-1.0" (with gst_all_1; [ gstreamer.out gst-plugins-base gst-plugins-good ]);
  py = python3.withPackages (p: [ p.pygobject3 ]);
  typelibs = lib.makeSearchPath "lib/girepository-1.0" [ gtk4 glib.out pango.out gdk-pixbuf graphene harfbuzz gobject-introspection webkitgtk_6_0 libsoup_3 ];
  desktop = a: makeDesktopItem {
    name = a.cls;
    desktopName = a.name;
    comment = a.comment;
    exec = a.cls;
    icon = "${./icons + "/${a.cls}.svg"}";
    startupWMClass = a.cls;
    categories = [ "Utility" ];
  };
in
runCommand "webapp" { nativeBuildInputs = [ makeWrapper ]; meta.mainProgram = "webapp"; } ''
  mkdir -p $out/lib/webapp $out/bin $out/share/applications
  cp ${./webapp.py} $out/lib/webapp/webapp.py
  ${py}/bin/python3 -m py_compile $out/lib/webapp/webapp.py
  makeWrapper ${py}/bin/python3 $out/bin/webapp --add-flags "$out/lib/webapp/webapp.py" \
    --prefix GI_TYPELIB_PATH : ${typelibs} \
    --prefix GIO_EXTRA_MODULES : ${glib-networking}/lib/gio/modules \
    --prefix GST_PLUGIN_SYSTEM_PATH_1_0 : ${gstPlugins} \
    --set-default WEBKIT_DISABLE_DMABUF_RENDERER 1
  ${lib.concatMapStrings (a: ''
    makeWrapper $out/bin/webapp $out/bin/${a.cls} \
      --add-flags ${lib.escapeShellArg (lib.escapeShellArgs ([ "--url" a.url "--class" a.cls "--name" a.name ] ++ lib.optional (a.glass or false) "--glass"))} \
      ${lib.optionalString (a.glass or false) "--set WEBKIT_DISABLE_DMABUF_RENDERER 0"}
    cp ${desktop a}/share/applications/* $out/share/applications/
  '') apps}
''

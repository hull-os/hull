# screenhost — shows a screen bundle (a static web page built on @chris/ui/screens) full-screen: a GTK 4 layer-shell
# window with a WebKit view (full-screen window where there is no layer-shell), and a message bridge to the page
# (window.host.call / on). Speaks greetd IPC for the login screen. It lives in the Nix store, so the greeter can run it
# as user `greeter` without ~/.config. The login greeter and the first-boot onboarding are bundles for it.
#   screenhost --bundle DIR [--greetd] [--user NAME] [--theme CSS] [--session-cmd CMD] [--windowed] [--debug]
#   share/screenhost/sample   a sample bundle: a ping button and a greetd test form
#   fake-greetd SOCKET        a stand-in greetd (password "demo") for tests, never on the real machine
# tier: apply
# touches: secrets
# run-by: greetd (the login greeter); onboarding runs it in the user's session
# see: docs/screenhost.md
{ lib, runCommand, makeWrapper, python3, gtk4, gtk4-layer-shell, glib, pango, gdk-pixbuf, graphene, harfbuzz, gobject-introspection, webkitgtk_6_0, libsoup_3 }:

let
  py = python3.withPackages (p: [ p.pygobject3 ]);
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [ ./screenhost.py ./greetd.py ./firstboot.py ./harness.py ./theme.py ./model.py ./fake_greetd.py ./test_greetd.py ./test_firstboot.py ./test_harness.py ./test_theme.py ./test_model.py ./sample ];
  };
  typelibs = lib.makeSearchPath "lib/girepository-1.0" [ gtk4 gtk4-layer-shell glib.out pango.out gdk-pixbuf graphene harfbuzz gobject-introspection webkitgtk_6_0 libsoup_3 ];
in
runCommand "screenhost" { nativeBuildInputs = [ makeWrapper ]; meta.mainProgram = "screenhost"; } ''
  mkdir -p $out/lib/screenhost $out/bin $out/share/screenhost
  cp ${src}/screenhost.py ${src}/greetd.py ${src}/firstboot.py ${src}/harness.py ${src}/theme.py ${src}/model.py ${src}/fake_greetd.py $out/lib/screenhost/
  cp -r ${src}/sample $out/share/screenhost/sample
  (cd ${src} && ${py}/bin/python3 -m unittest -q test_greetd test_firstboot test_harness test_theme test_model)
  # gtk4-layer-shell must load before libwayland-client, hence LD_PRELOAD
  makeWrapper ${py}/bin/python3 $out/bin/screenhost --add-flags "$out/lib/screenhost/screenhost.py" \
    --prefix GI_TYPELIB_PATH : ${typelibs} \
    --prefix LD_PRELOAD : ${gtk4-layer-shell}/lib/libgtk4-layer-shell.so \
    --set-default WEBKIT_DISABLE_DMABUF_RENDERER 1
  makeWrapper ${py}/bin/python3 $out/bin/fake-greetd --add-flags "$out/lib/screenhost/fake_greetd.py"
''

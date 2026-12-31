# Two-stage Rust builds for our Tauri apps (docs/system-service.md → Offline builds), so a change to an app's own code
# recompiles only its own crate:
#   stage 1 `<app>-deps`  compiles only the dependencies (a dummy app crate, the same `cargo tauri build`) and keeps
#                         cargo's target dir; it depends only on the Cargo files, so it is rebuilt only when
#                         Cargo.toml / Cargo.lock / build.rs / tauri.conf.json / capabilities / icons change;
#   stage 2 (the app)     restores that target dir before building (`preBuild` below), so cargo finds every
#                         dependency compiled and builds just the app.
# Stage 1's source is a *filtered copy identified by its contents* (builtins.path): the same Cargo files give the same
# store path, so stage 1 stays cached across commits. (Browse's first version copied the files with runCommand, which
# Nix identifies by its inputs, i.e. the whole source: every commit made a "new" stage 1 and recompiled everything.)
#
# Usage, in an app's buildRustPackage:
#   rust = import ../lib/rust-deps.nix { inherit lib rustPlatform zstd; } {
#     inherit pname version src cargoRoot buildInputs; nativeBuildInputs = <the app's, without the npm hook>; };
#   cargoDeps = rust.cargoDeps;  nativeBuildInputs = [ … zstd ];  preBuild = rust.preBuild + "…";
{ lib, rustPlatform, zstd }:
{
  pname, version, src, cargoRoot, buildInputs, nativeBuildInputs,
  # shell lines both stages run first in preBuild (must be the same, or cargo sees a different environment)
  preBuildBoth ? "",
}:
let
  # ONE vendored-sources directory shared by both stages: cargo records absolute source paths in its fingerprints.
  # The lockfile as its own content-identified file: referring to it inside `src` would tie the vendor dir (and so
  # stage 1) to the whole source, and every commit would rebuild it.
  cargoDeps = rustPlatform.importCargoLock {
    lockFile = builtins.path { name = "Cargo.lock"; path = "${src}/${cargoRoot}/Cargo.lock"; };
  };

  keep = [ "Cargo.toml" "Cargo.lock" "build.rs" "tauri.conf.json" "capabilities" "icons" "gen" ];
  depsSrc = builtins.path {
    # "source", like stage 2's: Nix unpacks into /build/<name>, and cargo records absolute target-dir paths
    name = "source";
    path = src;
    filter = path: type:
      let rel = lib.removePrefix (toString src + "/") (toString path);
      in lib.hasPrefix (rel + "/") (cargoRoot + "/")   # a parent of cargoRoot (e.g. "apps")
        || (lib.hasPrefix (cargoRoot + "/") rel
            && builtins.elem (builtins.head (lib.splitString "/" (lib.removePrefix (cargoRoot + "/") rel))) keep);
  };

  conf = builtins.fromJSON (builtins.readFile "${src}/${cargoRoot}/tauri.conf.json");
  frontendDist = conf.build.frontendDist or "../dist";   # relative to cargoRoot; must exist for tauri build

  deps = rustPlatform.buildRustPackage {
    pname = "${pname}-deps";
    inherit version buildInputs cargoRoot cargoDeps;
    src = depsSrc;
    buildAndTestSubdir = cargoRoot;
    nativeBuildInputs = nativeBuildInputs ++ [ zstd ];
    # a dummy app (main.rs and lib.rs: either may be the crate's target) and an empty frontend
    postUnpack = ''
      mkdir -p "$sourceRoot/${cargoRoot}/src" "$sourceRoot/${cargoRoot}/${frontendDist}"
      chmod -R u+w "$sourceRoot"
      echo 'fn main() {}' > "$sourceRoot/${cargoRoot}/src/main.rs"
      echo "" > "$sourceRoot/${cargoRoot}/src/lib.rs"
      echo '<!doctype html>' > "$sourceRoot/${cargoRoot}/${frontendDist}/index.html"
    '';
    doCheck = false;
    dontFixup = true;
    # no frontend here: skip tauri's beforeBuildCommand
    tauriBuildFlags = [ "--config" ''{"build":{"beforeBuildCommand":""}}'' ];
    preBuild = preBuildBoth;
    installPhase = ''
      runHook preInstall
      mkdir -p $out
      tar -C target -cf - . | zstd -T$NIX_BUILD_CORES -3 -o $out/target.tar.zst
      runHook postInstall
    '';
  };
in
{
  inherit cargoDeps deps;
  # stage 2: restore stage 1's target dir; drop its dummy bundle; make the vendored sources as old as in the store
  # (cargo recompiles a crate whose source is newer than its output, and they were just copied: fresh mtimes)
  preBuild = ''
    ${preBuildBoth}
    mkdir -p target
    zstd -d --stdout ${deps}/target.tar.zst | tar -x -C target
    chmod -R u+w target
    rm -rf target/*/release/bundle
    find "$NIX_BUILD_TOP/cargo-vendor-dir" -exec touch -h -d @1 {} +
  '';
}

# npm packages for our apps, one fetch per package (nixpkgs importNpmLock: verified by package-lock.json's integrity),
# so a lockfile change downloads only what changed, and nothing at all when sysbuild seeded it from ~/.npm
# (docs/system-service.md → Offline builds). Packages only for other platforms (optional, with an os/cpu/libc this
# machine isn't: esbuild/rollup/lightningcss builds for Windows, Mac, ARM, musl…) get an empty placeholder instead of a
# download: npm skips them on this machine without opening them.
# Takes the npm root, or { npmRoot; local = { "node_modules/@chris/x" = <source>; }; } for packages the lockfile links
# to a folder outside the app (`file:../…`): the sandbox has no such folder, so they come from the given source instead.
{ lib, importNpmLock, runCommand }:
args:
let
  npmRoot = if builtins.isAttrs args && args ? npmRoot then args.npmRoot else args;
  local = if builtins.isAttrs args && args ? local then args.local else { };
  lock = lib.importJSON (npmRoot + "/package-lock.json");
  # one field (os, cpu or libc) rules this machine out: a list of allowed values without ours, or "!ours"
  excludes = ours: values:
    (builtins.elem "!${ours}" values)
    || (builtins.any (v: !(lib.hasPrefix "!" v)) values && !(builtins.elem ours values));
  foreign = m:
    (m.optional or false)
    && (excludes "linux" (m.os or [ ]) || excludes "x64" (m.cpu or [ ]) || excludes "glibc" (m.libc or [ ]));
  placeholder = runCommand "npm-package-not-for-this-machine" { } ''
    mkdir -p $out && echo '{"name":"placeholder","version":"0.0.0"}' > $out/package.json
  '';
in
importNpmLock {
  inherit npmRoot;
  packageSourceOverrides = lib.mapAttrs (_: _: placeholder)
    (lib.filterAttrs (path: m: path != "" && foreign m) lock.packages) // local;
}

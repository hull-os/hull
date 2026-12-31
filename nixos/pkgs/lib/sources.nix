# Where the image gets the companion repos it builds apps from: each pinned to one public commit (pins.toml, kept by
# `hull-release pin`). Replaces the owner's nixos/pkgs/lib/sources.nix (local checkouts). Same names, same shape:
# arguments for builtins.fetchGit.
let
  pins = builtins.fromTOML (builtins.readFile ./pins.toml);
  repo = name: rev:
    if pins.org == "" || rev == "" then throw "the ${name} repo isn't pinned yet: run `hull-release pin` (docs/iso.md → Build)"
    else { url = "https://github.com/${(pins.owners or { }).${name} or pins.org}/${pins.names.${name} or name}"; ref = "main"; inherit rev; };
in
builtins.mapAttrs repo pins.repos

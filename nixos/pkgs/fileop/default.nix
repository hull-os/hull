# fileop — file operations with undo for the whole system: copy, move, rename, trash, restore, one shared history.
#   fileop [--by WHO] [--json] copy|move SRC… DEST [--progress]   never overwrites; across drives too
#   fileop rename PATH NEW | trash PATH… | restore ID… | trash-list | empty [ID…] --yes
#   fileop undo [ID] [--of WHO] | redo [ID] [--of WHO] | history [--of WHO] [-n N]
#   Delete is always the system trash (a drive's own .Trash-1000 on other drives); undo never destroys data;
#   emptying the trash is the one permanent action. Agents pass --by (claude, agent:local); Browse uses --by browse.
#   Built from the committed main of ~/src/fileop; its tests run there (`cargo test`: real files, real trash).
# tier: apply
# tier do: copy, move, rename, trash, restore, undo, redo
# tier read: history, trash-list
# undo copy, move, rename, trash, restore: fileop undo {after}
# after: fileop history -n 1 --of {by}
# see: docs/fileop.md
# card copy, move, rename, trash, restore: action files
{ lib, rustPlatform }:

let
  # the committed main branch, like the apps: unfinished edits in the checkout can't break a build
  src = builtins.fetchGit (import ../lib/sources.nix).fileop;
in
rustPlatform.buildRustPackage {
  pname = "fileop";
  version = "0.1.0";
  inherit src;
  cargoLock.lockFile = "${src}/Cargo.lock";
  # the tests use the real home trash and $HOME, which the build sandbox doesn't have: they run in the repo
  doCheck = false;
  meta = {
    description = "File operations with undo, one shared history (docs/fileop.md)";
    mainProgram = "fileop";
  };
}

# Hull: a desktop an AI agent can manage. One host, `vm`: the generic desktop (nixos/modules/desktop.nix) for a generic
# user, the planner on its own local Postgres. Your own changes go in nixos/local/ (never changed by an update).
# nixpkgs is pinned in flake.lock. Build: nix build .#nixosConfigurations.vm.config.system.build.toplevel
# The bootable disk image: HULL_RELEASE_REPO=<the bare release repo> nix build --impure .#image  (docs/iso.md → Image)
{
  description = "Hull: a desktop an AI agent can manage";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/1fbe61b5b2777efca71359c92e61e1a638760997";

  outputs = { self, nixpkgs }:
    let
      vm = nixpkgs.lib.nixosSystem {
        system = "x86_64-linux";
        modules = [ ./nixos/modules/desktop.nix ./nixos/hosts/vm.nix ];
      };
      # The image carries the release as a bare repo at /etc/hull/upstream.git (offline first boot clones it to ~/system).
      withRepo = vm.extendModules {
        modules = [ ({ lib, ... }: {
          # A big sparse virtual disk (the qcow2 is the same download): the first-boot hardware check needs free space for a
          # model, and the root filesystem grows into it on first boot (docs/iso.md → Hardware check and models).
          virtualisation.diskSize = 40 * 1024;
          environment.etc."hull/upstream.git".source =
            builtins.path { path = /. + builtins.getEnv "HULL_RELEASE_REPO"; name = "hull-release-repo"; };
        }) ];
      };
    in {
      nixosConfigurations.vm = vm;
      packages.x86_64-linux.image = withRepo.config.system.build.images.qemu-efi;
    };
}

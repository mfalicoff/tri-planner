{
  description = "Tri Planner development shell";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs =
    { nixpkgs, ... }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "x86_64-darwin"
        "aarch64-darwin"
      ];
      forAllSystems = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
    in
    {
      devShells = forAllSystems (
        pkgs:
        let
          python = pkgs.python312;
          # Prebuilt wheels from PyPI (OR-Tools, cryptography, argon2) link against these.
          wheelLibs = [
            pkgs.stdenv.cc.cc.lib
            pkgs.zlib
          ];
        in
        {
          default = pkgs.mkShell {
            packages = [
              python
              pkgs.uv
              pkgs.git
              pkgs.gh
            ]
            ++ pkgs.lib.optionals pkgs.stdenv.hostPlatform.isLinux [ pkgs.chromium ];

            env = {
              # uv uses this Python instead of downloading its own, which wouldn't run on NixOS.
              UV_PYTHON = "${python}/bin/python3";
              UV_PYTHON_DOWNLOADS = "never";
            }
            // pkgs.lib.optionalAttrs pkgs.stdenv.hostPlatform.isLinux {
              LD_LIBRARY_PATH = pkgs.lib.makeLibraryPath wheelLibs;
              # docs/design/render.py renders the designs with this Chromium.
              TRI_PLANNER_DESIGN_CHROME = "${pkgs.chromium}/bin/chromium";
            };

            shellHook = ''
              uv sync --quiet
              echo "Tri Planner dev shell: uv run tri-planner, uv run pytest"
            '';
          };
        }
      );
    };
}

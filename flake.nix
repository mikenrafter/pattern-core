{
  description = "Shared AST scanner and curated pattern repository";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" "x86_64-darwin" "aarch64-darwin" ];
      forEachSystem = nixpkgs.lib.genAttrs systems;

      mkPatternCore = pkgs:
        let
          py = pkgs.python313Packages;
        in
        assert pkgs.lib.assertMsg
          (pkgs.lib.versionAtLeast py.ast-grep-py.version "0.42.3")
          "pattern-core requires ast-grep-py >= 0.42.3, got ${py.ast-grep-py.version}";
        py.buildPythonApplication {
          pname = "pattern-core";
          version = "0.1.0";
          pyproject = true;
          src = ./.;

          build-system = [ py.setuptools ];
          dependencies = [
            py.ast-grep-py
            py.jsonschema
          ];
          nativeCheckInputs = [ pkgs.git ];
          checkPhase = ''
            runHook preCheck
            python -m unittest discover -s tests -v
            python -m pattern_core verify
            runHook postCheck
          '';
          pythonImportsCheck = [ "pattern_core" ];
        };
    in
    {
      packages = forEachSystem (system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
        in
        {
          default = mkPatternCore pkgs;
          pattern-core = mkPatternCore pkgs;
        }
      );

      devShells = forEachSystem (system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          py = pkgs.python313Packages;
        in
        {
          default = pkgs.mkShell {
            packages = [
              (pkgs.python313.withPackages (ps: [ py.ast-grep-py ps.jsonschema ]))
              pkgs.git
            ];
          };
        }
      );
    };
}

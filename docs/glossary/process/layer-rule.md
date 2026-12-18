**Layer rule**:
The order our packages may import each other in: `kernel` ← `contract` ← {`features`, `ports`} ← `runtimes` ← `agents`, each importing only those to its left, with `features` and `ports` never importing each other. `lint-imports` checks it in `just check` (D1).
_Avoid_: invariant 1 (that one is about which third-party libraries a package may import)

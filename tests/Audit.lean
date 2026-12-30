import Lean
import StablecoinLedger.Rpc

open Lean in
run_cmd do
  let modules := #[`StablecoinLedger.Journal, `StablecoinLedger.Model, `StablecoinLedger.Diagnostics,
                   `StablecoinLedger, `StablecoinLedger.Rpc]
  let env ← getEnv
  let mut count : Nat := 0
  let mut seen : Nat := 0
  for mod in env.header.moduleNames, data in env.header.moduleData do
    if modules.contains mod then
      seen := seen + 1
      for info in data.constants do
        if info.isAxiom then throwError "unexpected axiom declaration: {info.name}"
        if info.isTheorem then
          count := count + 1
          for name in ← collectAxioms info.name do
            unless [``propext, ``Classical.choice, ``Quot.sound].contains name do
              throwError "unexpected axiom dependency {name} in {info.name}"
  unless seen == modules.size && count != 0 do
    throwError "incomplete audit"
  logInfo m!"checked {count} theorem declarations in {seen} modules"

#print axioms StablecoinLedger.transport
#print axioms StablecoinLedger.ready_iff_depth
#print axioms StablecoinLedger.Valid.same_block
#print axioms StablecoinLedger.at_cut
#print axioms StablecoinLedger.sound
#print axioms StablecoinLedger.complete
#print axioms StablecoinLedger.attribution_necessary
#print axioms StablecoinLedger.Rpc.mintSound
#print axioms StablecoinLedger.Rpc.mintComplete
#print axioms StablecoinLedger.Rpc.MintValid.distinct
#print axioms StablecoinLedger.Rpc.Bound.exact_entry
#print axioms StablecoinLedger.Rpc.Bound.observed
#print axioms StablecoinLedger.Rpc.Accounted.uncredited
#print axioms StablecoinLedger.Rpc.Accounted.first_unique
#print axioms StablecoinLedger.Rpc.settle

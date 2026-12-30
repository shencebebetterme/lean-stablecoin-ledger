import StablecoinLedger.Model

namespace StablecoinLedger

/-- Compare multiplicities, so a duplicate can be witnessed even when the
same row is present in both multisets. Order the pair as observed, required. -/
def copies (t : Trace) (index : Nat) (row : Posting) : Nat × Nat :=
  match t.frames[index]? with
  | none => (0, 0)
  | some f =>
    let before := ((t.frames.take index).getLast?.map (·.active t.policy)).getD []
    let expected := adjustments before (f.active t.policy)
    (f.batch.count row, expected.count row)

/-- Preserve *everything* except the order ID on each journal row. This
includes per-order snapshots, all amounts, keys, notifications and receipts. -/
def withoutAttribution (t : Trace) : Trace :=
  { t with frames := t.frames.map fun f =>
    { f with batch := f.batch.map fun r => {r with orderId := 0} } }

end StablecoinLedger

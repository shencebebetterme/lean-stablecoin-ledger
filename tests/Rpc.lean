import StablecoinLedger.Rpc

/-! Direct typed tests exercise the kernel boundary without a JSON parser. -/
namespace RpcTests
open StablecoinLedger StablecoinLedger.Rpc
set_option maxRecDepth 65536

private def event (i recipient : Nat) : Log :=
  ⟨101, 0, 91, 1, i, 20, [signature, 8, recipient], some 1234567, false⟩

private def credit (i order : Nat) : Entry :=
  ⟨0, ⟨31337, 20, 91, 101, i⟩, order, ⟨1234567, 6⟩⟩

private def input (first : Log) (size : Nat) : Capture :=
  let tx : Receipt := ⟨101, 0, 91, 1, true, [first, event 1 9]⟩
  let block : Rpc.Block := ⟨1, 91, 90, [101], [tx], [size]⟩
  let opening := [⟨20, 9, 0, 90, 0⟩, ⟨20, 10, 0, 90, 0⟩]
  let wallet := [⟨20, 9, 1, 91, 1234567⟩, ⟨20, 10, 1, 91, 1234567⟩]
  let view : View := ⟨0, 31337, 0, 90, 20, 90, 6, opening, [block], wallet,
    [credit 0 4102, credit 1 4101], [⟨0, 4101, ⟨1234567, 6⟩⟩, ⟨0, 4102, ⟨1234567, 6⟩⟩]⟩
  ⟨.payment, 31337, 20, 6, 1, 0, 90,
    [⟨4101, 8, 9, ⟨1234567, 6⟩, ⟨0, 0⟩⟩, ⟨4102, 8, 10, ⟨1234567, 6⟩, ⟨0, 0⟩⟩], [view]⟩

private def original := input (event 0 10) 2

example : Settled original original.trace :=
  settle (by decide +kernel) (sound (by decide +kernel)) (by decide +kernel)

-- Receipt metadata and the log-count boundary matter even when the
-- normalized transfer trace alone does not reveal the disagreement.
example : ¬ Bound (input { event 0 10 with removed := true } 2) original.trace ∧
    ¬ Bound (input { event 0 10 with txIndex := 1 } 2) original.trace ∧
    ¬ Bound (input (event 0 10) 1) original.trace := by decide +kernel

private def collapsed : Trace :=
  let f := original.trace.frames[0]'(by decide +kernel)
  { original.trace with frames := [{ f with
      batch := [Entry.post 6 (credit 0 4102), Entry.post 6 (credit 0 4101)] }] }

-- Keep both order IDs, deltas and every posted balance, but collapse
-- logIndex to the first position in the transaction. The resulting journal
-- is impossible by first-batch uniqueness, without rerunning the checker.
example :
    collapsed.frames.map Frame.posted = original.trace.frames.map Frame.posted ∧
    ((collapsed.frames.flatMap Frame.batch).map (fun r => (r.orderId, r.delta))) =
    ((original.trace.frames.flatMap Frame.batch).map (fun r => (r.orderId, r.delta))) ∧
    ¬ Accounted .payment collapsed := by
  refine ⟨by decide +kernel, by decide +kernel, ?_⟩
  intro h
  have hu := h.first_unique (f := collapsed.frames[0]'(by decide +kernel)) (fs := []) rfl
  exact absurd hu (by decide +kernel)

example : Amount.units ⟨-250001, 6⟩ 6 = -250001 ∧
    Amount.units ⟨125, 2⟩ 6 = 1250000 := by decide +kernel

end RpcTests

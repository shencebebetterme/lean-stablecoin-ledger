import StablecoinLedger

/-! Check the typed API directly. The JSON adapter already rejects contradictory
observations of a block, so these tests must not depend on the adapter. -/
namespace HistoryTests
open StablecoinLedger

private def policy : Policy := ⟨31337, 17, 2, 0, 10, [⟨4101, 8, 9, 1000000, 250000⟩]⟩

private def observed : Block :=
  ⟨1, 11, 10, [⟨⟨31337, 17, 11, 21, 0⟩, 8, 9, 1000000⟩]⟩

private def pending : Frame := ⟨[observed], [1000000], [], [], [0]⟩
private def anchor : Frame := ⟨[], [0], [], [], [0]⟩
private def emptyBlock (hash : Nat) : Frame := ⟨[⟨1, hash, 10, []⟩], [0], [], [], [0]⟩
private def revisit (last : Frame) : Trace := ⟨policy, [pending, anchor, last]⟩

-- Both branches are well formed. The payment never reaches two confirmations.
example : Valid (revisit pending) := sound (by decide +kernel)
example : Valid (revisit (emptyBlock 12)) := sound (by decide +kernel)
example : Valid ⟨policy, [anchor, emptyBlock 11]⟩ := sound (by decide +kernel)

-- Reuse the old block hash after an intervening view, dropping its transfer.
-- Even with an empty journal and the right wallet in each view, this fails.
example : problem (revisit (emptyBlock 11)) = some (0, .headers) := by decide +kernel
example : ¬ Valid (revisit (emptyBlock 11)) := by
  intro h
  have eq := h.same_block (f := pending) (g := emptyBlock 11)
    (b := observed) (c := ⟨1, 11, 10, []⟩)
    (by decide +kernel) (by decide +kernel) (by decide +kernel) (by decide +kernel) rfl
  exact absurd eq (by decide +kernel)

end HistoryTests

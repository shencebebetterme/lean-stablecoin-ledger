import Std

/-! The journal is append-only. Each atomic batch reverses disappeared postings
and introduces new ones. A database is free to order the rows within the batch.
The proof below works for *any* selector on log identity and order. Comparing
only the sum over all orders would lose the provenance of an individual row. -/

namespace StablecoinLedger

/-- One mined occurrence of an ERC-20 transfer, including the fork it was on. -/
structure Key where
  chainId : Nat
  token : Nat
  blockHash : Nat
  txHash : Nat
  logIndex : Nat
  deriving DecidableEq

/-- Signed base units. A reversal negates the original posting on that same key. -/
structure Posting where
  key : Key
  orderId : Nat
  delta : Int
  deriving DecidableEq

abbrev Selector := Key → Nat → Bool

def Posting.reverse (r : Posting) : Posting := { r with delta := -r.delta }

def Posting.amount (select : Selector) (r : Posting) : Int :=
  if select r.key r.orderId then r.delta else 0

def net (select : Selector) (book : List Posting) : Int :=
  (book.map (Posting.amount select)).sum

def minus (a b : List Posting) := a.filter (fun r => !b.contains r)

def adjustments (before after : List Posting) : List Posting :=
  ((minus before after).map Posting.reverse) ++ minus after before

def Unique (book : List Posting) : Prop := (book.map Posting.key).Nodup

instance (book : List Posting) : Decidable (Unique book) :=
  inferInstanceAs (Decidable (book.map Posting.key).Nodup)

theorem Unique.nodup {book : List Posting} (h : Unique book) : book.Nodup := by
  apply List.Pairwise.imp (R := fun a b : Posting => a.key ≠ b.key)
  · exact fun ne eq => ne (congrArg Posting.key eq)
  · exact List.pairwise_map.mp h

@[simp] theorem net_nil (s : Selector) : net s [] = 0 := by rfl

@[simp] theorem net_cons (s : Selector) (x : Posting) (xs : List Posting) :
    net s (x :: xs) = x.amount s + net s xs := by
  simp only [net, List.map_cons, List.sum_cons]

theorem net_append (s : Selector) (a b : List Posting) :
    net s (a ++ b) = net s a + net s b := by
  simp only [net, List.map_append, List.sum_append]

/-- Atomic exposure lets a writer insert independent postings in any order. -/
theorem net_perm (s : Selector) {a b : List Posting} (h : a.Perm b) :
    net s a = net s b := by
  induction h with
  | nil => rfl
  | cons _ _ ih => simp only [net_cons, ih]
  | swap => simp only [net_cons]; omega
  | trans _ _ ih jh => exact ih.trans jh

theorem net_reverse (s : Selector) (a : List Posting) :
    net s (a.map Posting.reverse) = -net s a := by
  induction a with
  | nil => simp
  | cons x xs ih =>
    have neg : x.reverse.amount s = -x.amount s := by
      change (if s x.key x.orderId then -x.delta else (0 : Int)) =
        -(if s x.key x.orderId then x.delta else (0 : Int))
      split <;> omega
    simp only [List.map_cons, net_cons, ih, neg]
    omega

private theorem common_perm {a b : List Posting} (ha : Unique a) (hb : Unique b) :
    (a.filter b.contains).Perm (b.filter a.contains) := by
  apply (List.perm_ext_iff_of_nodup (List.filter_sublist.nodup ha.nodup)
    (List.filter_sublist.nodup hb.nodup)).mpr
  intro x
  simp only [List.mem_filter, List.contains_iff_mem, and_comm]

private theorem partition_net (s : Selector) (a b : List Posting) :
    net s (a.filter b.contains) + net s (minus a b) = net s a := by
  rw [← net_append]
  exact net_perm s (List.filter_append_perm b.contains a)

/-- Shared entries cancel, so even a re-mined transaction does not change the net
twice. Requires uniqueness on each branch separately, never across branches. -/
theorem transport (s : Selector) {before after batch : List Posting}
    (h₁ : Unique before) (h₂ : Unique after)
    (hj : batch.Perm (adjustments before after)) :
    net s before + net s batch = net s after := by
  have ha := partition_net s before after
  have hb := partition_net s after before
  have hc := net_perm s (common_perm h₁ h₂)
  rw [net_perm s hj, adjustments, net_append, net_reverse]
  omega

def onKey (k : Key) : Selector := fun k' _ => decide (k = k')

theorem not_present {k : Key} {book : List Posting} (h : k ∉ book.map Posting.key) :
    net (onKey k) book = 0 := by
  induction book with
  | nil => rfl
  | cons x xs ih =>
    simp only [List.map_cons, List.mem_cons, not_or] at h
    simp [ih h.2, Posting.amount, onKey, h.1]

/-- No split or duplicated log can contribute more than its own delta. -/
theorem counted_once {r : Posting} {book : List Posting} (hu : Unique book) (hr : r ∈ book) :
    net (onKey r.key) book = r.delta := by
  induction book with
  | nil => contradiction
  | cons x xs ih =>
    simp only [Unique, List.map_cons, List.nodup_cons] at hu
    rcases List.mem_cons.mp hr with hx | hx
    · subst x
      rw [net_cons, not_present hu.1]
      simp [Posting.amount, onKey]
    · have ne : r.key ≠ x.key := by
        intro eq
        exact hu.1 (eq ▸ List.mem_map_of_mem hx)
      rw [net_cons, ih hu.2 hx]
      simp [Posting.amount, onKey, ne]

end StablecoinLedger

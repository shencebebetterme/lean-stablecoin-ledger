import StablecoinLedger.Diagnostics

/-! Verification of committed merchant refreshes against finality-qualified
receipts. The checker compares adjacent views for journal adjustments and
all repeated block observations for consistency. Soundness accounts for
the entire journal at every cut. -/

namespace StablecoinLedger

inductive Reason where
  | policy | headers | route | limit | wallet | notice | journal | posted
  deriving DecidableEq

/-- First unsatisfied obligation in a single refresh, in source-to-sink order. -/
def Frame.review (f : Frame) (p : Policy) (past : List Key) (prior : List Posting) :
    Option Reason :=
  if !f.headers p then some .headers
  else if !f.routed p then some .route
  else if !f.limits p then some .limit
  else if f.wallet ≠ balances p (book p f.logs) then some .wallet
  else if !f.known past then some .notice
  else if ¬ f.batch.Perm (adjustments prior (f.active p)) then some .journal
  else if f.posted ≠ balances p (f.active p) then some .posted
  else none

def inspect (p : Policy) (index : Nat) (past : List Key) (prior : List Posting) :
    List Frame → Option (Nat × Reason)
  | [] => none
  | f :: frames =>
    if f.Agrees frames then
      match f.review p past prior with
      | some reason => some (index, reason)
      | none => inspect p (index + 1) (f.visible past) (f.active p) frames
    else some (index, .headers)

def problem (t : Trace) : Option (Nat × Reason) :=
  if t.policy.ok && !t.frames.isEmpty then inspect t.policy 0 [] [] t.frames
  else some (0, .policy)

def check (t : Trace) : Bool := (problem t).isNone

/-- A committed prefix agrees with a full canonical rebuild for *every*
selection of log occurrences and orders. This also covers selectors which do
not appear in the local refresh checks, including individual orphaned keys. -/
structure Reconciled (p : Policy) (journal : List Posting) (f : Frame) : Prop where
  amounts : ∀ select, net select journal = net select (f.active p)
  balances_match : f.posted = balances p journal
  credit_once : ∀ e ∈ f.ready p, ∃ o ∈ p.orders, routes e o = true ∧
    net (onKey e.key) journal = (allocate e o).delta
  absent_zero : ∀ k, k ∉ (f.ready p).map Transfer.key → net (onKey k) journal = 0

/-- Each occurrence of a frame must satisfy the policy, post *exactly* the
adjacent-view differences once (up to row ordering) and agree with the
entire prefix. No invariant is restricted to the final balances. -/
def History (p : Policy) (past : List Key) (prior journal : List Posting) :
    List Frame → Prop
  | [] => True
  | f :: fs =>
    (f.headers p = true ∧ f.Agrees fs) ∧ f.routed p = true ∧ f.limits p = true ∧
    f.wallet = balances p (book p f.logs) ∧ f.known past = true ∧
    f.batch.Perm (adjustments prior (f.active p)) ∧
    Reconciled p (journal ++ f.batch) f ∧
    History p (f.visible past) (f.active p) (journal ++ f.batch) fs

def Valid (t : Trace) : Prop :=
  t.policy.ok = true ∧ t.frames ≠ [] ∧ History t.policy [] [] [] t.frames

private theorem History.consistent {p : Policy} {past : List Key}
    {prior journal : List Posting} {fs : List Frame} (h : History p past prior journal fs) :
    (fs.flatMap Frame.blocks).Pairwise (fun b c => b.hash = c.hash → b = c) := by
  induction fs generalizing past prior journal with
  | nil => simp
  | cons f fs ih =>
    obtain ⟨⟨headers, agree⟩, _, _, _, _, _, _, tail⟩ := h
    simp only [Frame.headers, Bool.and_eq_true, decide_eq_true_eq] at headers
    have unique := (List.nodup_cons.mp headers.1.1.2).2
    have distinct := List.pairwise_map.mp unique
    rw [List.flatMap_cons, List.pairwise_append]
    exact ⟨distinct.imp (fun ne eq => False.elim (ne eq)), ih tail, agree⟩

/-- A block hash determines one complete observed block throughout a valid
recording, including after switching away from its branch and back. -/
theorem Valid.same_block {t : Trace} (h : Valid t) {f g : Frame} {b c : Block}
    (hf : f ∈ t.frames) (hb : b ∈ f.blocks) (hg : g ∈ t.frames) (hc : c ∈ g.blocks)
    (hash : b.hash = c.hash) : b = c := by
  have p := History.consistent h.2.2
  have all := List.Pairwise.forall_of_forall_of_flip (fun _ _ _ => rfl) p
    (p.imp (fun rule eq => (rule eq.symm).symm))
  exact all (List.mem_flatMap.mpr ⟨f, hf, hb⟩) (List.mem_flatMap.mpr ⟨g, hg, hc⟩) hash

private theorem branch_none {α : Type} (c : Prop) [Decidable c] (x y : Option α) :
    (if c then x else y) = none ↔ (c ∧ x = none) ∨ (¬ c ∧ y = none) := by
  by_cases hc : c <;> simp [hc]

private theorem review_ok (f : Frame) (p : Policy) (past : List Key) (prior : List Posting) :
    f.review p past prior = none ↔
    f.headers p = true ∧ f.routed p = true ∧ f.limits p = true ∧
    f.wallet = balances p (book p f.logs) ∧ f.known past = true ∧
    f.batch.Perm (adjustments prior (f.active p)) ∧ f.posted = balances p (f.active p) := by
  simp [Frame.review, branch_none]

private theorem advance_ok (i : Nat) (f : Frame) (fs : List Frame)
    (p : Policy) (past : List Key) (prior : List Posting) :
    inspect p i past prior (f :: fs) = none ↔
    f.Agrees fs ∧ f.review p past prior = none ∧
      inspect p (i + 1) (f.visible past) (f.active p) fs = none := by
  by_cases agree : f.Agrees fs
  · rw [inspect, ite_eq_left agree, and_iff_right agree]
    cases f.review p past prior <;> simp
  · simp [inspect, agree]

private theorem balanced {a b : List Posting} (p : Policy)
    (h : ∀ s, net s a = net s b) : balances p a = balances p b := by
  simp only [balances, h]

theorem extend {p : Policy} {prior journal : List Posting} {f : Frame}
    (hu : Unique prior) (hp : ∀ s, net s journal = net s prior)
    (hr : f.routed p = true) (hj : f.batch.Perm (adjustments prior (f.active p)))
    (hb : f.posted = balances p (f.active p)) :
    Reconciled p (journal ++ f.batch) f := by
  have hn := Frame.routed_unique hr
  have hnets (s : Selector) : net s (journal ++ f.batch) = net s (f.active p) := by
    rw [net_append, hp, transport s hu hn hj]
  refine ⟨hnets, hb.trans (balanced p hnets).symm, ?_, ?_⟩
  · intro e he
    obtain ⟨o, ho, hm, hl⟩ := Frame.routed_allocates hr he
    exact ⟨o, ho, hm, (hnets _).trans (counted_once hn hl)⟩
  · intro k hk
    rw [hnets]
    apply not_present
    intro found
    obtain ⟨r, hr', rfl⟩ := List.mem_map.mp found
    obtain ⟨e, he, o, _, _, rfl⟩ := mem_book.mp hr'
    exact hk (List.mem_map_of_mem he)

private theorem replay_sound {p : Policy} {i : Nat} {past : List Key}
    {prior journal : List Posting} {fs : List Frame}
    (hu : Unique prior) (hp : ∀ s, net s journal = net s prior)
    (h : inspect p i past prior fs = none) : History p past prior journal fs := by
  induction fs generalizing i past prior journal with
  | nil => trivial
  | cons f fs ih =>
    rw [advance_ok, review_ok] at h
    obtain ⟨agree, ⟨ha, hr, hl, hw, hm, hj, hb⟩, ht⟩ := h
    have next := extend hu hp hr hj hb
    exact ⟨⟨ha, agree⟩, hr, hl, hw, hm, hj, next, ih (Frame.routed_unique hr) next.amounts ht⟩

private theorem replay_complete {p : Policy} {past : List Key}
    {prior journal : List Posting} {fs : List Frame}
    (h : History p past prior journal fs) (i : Nat) : inspect p i past prior fs = none := by
  induction fs generalizing i past prior journal with
  | nil => rfl
  | cons f fs ih =>
    rw [advance_ok, review_ok]
    obtain ⟨⟨ha, agree⟩, hr, hl, hw, hm, hj, hn, ht⟩ := h
    have hb := hn.balances_match.trans (balanced p hn.amounts)
    exact ⟨agree, ⟨ha, hr, hl, hw, hm, hj, hb⟩, ih ht _⟩

theorem check_iff (t : Trace) :
    check t = true ↔ t.policy.ok = true ∧ t.frames ≠ [] ∧ inspect t.policy 0 [] [] t.frames = none := by
  simp [check, problem, branch_none, and_assoc]

theorem sound {t : Trace} (h : check t = true) : Valid t := by
  obtain ⟨hp, hf, hrun⟩ := (check_iff t).mp h
  exact ⟨hp, hf, replay_sound (by decide) (fun _ => rfl) hrun⟩

theorem complete {t : Trace} (h : Valid t) : check t = true :=
  (check_iff t).mpr ⟨h.1, h.2.1, replay_complete h.2.2 0⟩

theorem refute {t : Trace} (h : check t = false) : ¬Valid t := by
  intro good
  exact Bool.false_ne_true (h.symm.trans (complete good))

/-- Extract the guarantee at an arbitrary cut without rechecking the journal. -/
theorem at_cut {p : Policy} {past : List Key} {prior journal : List Posting}
    (pre post : List Frame) (f : Frame)
    (h : History p past prior journal (pre ++ f :: post)) :
    Reconciled p (journal ++ (pre ++ [f]).flatMap Frame.batch) f := by
  induction pre generalizing past prior journal with
  | nil =>
    simpa only [List.nil_append, List.flatMap_singleton] using h.2.2.2.2.2.2.1
  | cons g gs ih =>
    have next := ih h.2.2.2.2.2.2.2
    simpa only [List.cons_append, List.flatMap_cons, List.append_assoc] using next

/-- Even access to every recorded balance and receipt cannot in general replace
the posting-to-order association. The contrast replay supplies both executions. -/
theorem attribution_necessary {a b : Trace} (ha : Valid a) (hb : ¬ Valid b)
    (h : withoutAttribution a = withoutAttribution b) :
    ¬ ∃ test : Trace → Bool, ∀ t, test (withoutAttribution t) = true ↔ Valid t := by
  rintro ⟨test, spec⟩
  have accept := (spec a).mpr ha
  rw [h] at accept
  exact hb ((spec b).mp accept)

end StablecoinLedger

namespace StablecoinLedger

/-- The same journal proof can be used with an explicitly separate policy
for a different source of credits, such as direct bridge mints. -/
theorem history_iff (p : Policy) (frames : List Frame) :
    inspect p 0 [] [] frames = none ↔ History p [] [] [] frames :=
  ⟨replay_sound (by decide) (fun _ => rfl), fun h => replay_complete h 0⟩

end StablecoinLedger

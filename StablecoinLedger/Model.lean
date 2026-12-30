import StablecoinLedger.Journal

/-! A bounded profile for a merchant with one fresh deposit address per checkout.
All EVM quantities are integers in the token's smallest unit. Finality here means
the configured minimum depth in a supplied contiguous view, not consensus. -/

namespace StablecoinLedger

structure Order where
  id : Nat
  payer : Nat
  deposit : Nat
  due : Nat
  refundCap : Nat
  deriving DecidableEq

structure Policy where
  chainId : Nat
  token : Nat
  confirmations : Nat
  anchorHeight : Nat
  anchorHash : Nat
  orders : List Order
  deriving DecidableEq

structure Transfer where
  key : Key
  sender : Nat
  recipient : Nat
  units : Nat
  deriving DecidableEq

structure Block where
  height : Nat
  hash : Nat
  parent : Nat
  transfers : List Transfer
  deriving DecidableEq

/-- A frame represents one committed refresh. Wallet and posted balances are
listed in the declared order of checkouts. Notifications may be duplicated,
stale or reordered. A batch contains only journal rows added by this refresh. -/
structure Frame where
  blocks : List Block
  wallet : List Int
  notices : List Key
  batch : List Posting
  posted : List Int
  deriving DecidableEq

structure Trace where
  policy : Policy
  frames : List Frame
  deriving DecidableEq

def Policy.ok (p : Policy) : Bool :=
  p.chainId != 0 && p.token != 0 && p.confirmations != 0 &&
  !p.orders.isEmpty && decide (p.orders.map Order.id).Nodup &&
  decide (p.orders.map Order.deposit).Nodup &&
  p.orders.all fun o =>
    o.due != 0 && o.deposit != 0 && o.payer != 0 && o.id != 0 &&
    o.refundCap ≤ o.due && !(p.orders.map Order.deposit).contains o.payer

/-- This is the checkout *policy*, which excludes partial invoices and zero
amounts. ERC-20 itself allows zero transfers. -/
def routes (e : Transfer) (o : Order) : Bool :=
  (e.sender == o.payer && e.recipient == o.deposit && e.units == o.due) ||
  (e.sender == o.deposit && e.recipient == o.payer && e.units != 0)

def allocate (e : Transfer) (o : Order) : Posting :=
  ⟨e.key, o.id, if e.recipient == o.deposit then (e.units : Int) else -(e.units : Int)⟩

def book (p : Policy) (logs : List Transfer) : List Posting :=
  logs.flatMap fun e => (p.orders.filter (routes e)).map (allocate e)

def Frame.logs (f : Frame) : List Transfer := f.blocks.flatMap Block.transfers

/-- Include a block at depth d when exactly d-1 or more successors follow it. -/
def Frame.ready (f : Frame) (p : Policy) : List Transfer :=
  (f.blocks.take (f.blocks.length + 1 - p.confirmations)).flatMap Block.transfers

def Frame.active (f : Frame) (p : Policy) := book p (f.ready p)

def balances (p : Policy) (lines : List Posting) : List Int :=
  p.orders.map fun o => net (fun _ id => id == o.id) lines

/-- Per-order credit first, followed only by refunds up to the approved cap. -/
def permitted (o : Order) (lines : List Posting) : Bool :=
  match lines.filter (fun r => r.orderId == o.id) with
  | [] => true
  | pay :: refunds =>
    pay.delta == (o.due : Int) && refunds.all (fun r => r.delta < 0) &&
    -(refunds.map Posting.delta).sum ≤ (o.refundCap : Int)

/-- Every block, including an empty one, must advance the contiguous history by one. -/
def linked : Nat → Nat → List Block → Bool
  | _, _, [] => true
  | height, parent, b :: bs =>
    b.height == height + 1 && b.parent == parent && linked b.height b.hash bs

def Frame.headers (f : Frame) (p : Policy) : Bool :=
  linked p.anchorHeight p.anchorHash f.blocks &&
  decide (p.anchorHash :: f.blocks.map Block.hash).Nodup &&
  (f.logs.all fun x => f.logs.all fun y =>
    x.key.txHash != y.key.txHash || x.key.blockHash == y.key.blockHash) &&
  f.blocks.all fun b =>
    decide (b.transfers.Pairwise fun x y => x.key.logIndex < y.key.logIndex) &&
    b.transfers.all fun e =>
      e.key.chainId == p.chainId && e.key.token == p.token && e.key.blockHash == b.hash

/-- Reobserving a block across any number of forks must preserve the height,
parent and ordered transfers. Different blocks can reuse a transaction hash. -/
abbrev Frame.Agrees (f : Frame) (later : List Frame) : Prop :=
  ∀ b ∈ f.blocks, ∀ c ∈ later.flatMap Frame.blocks, b.hash = c.hash → b = c

def Frame.routed (f : Frame) (p : Policy) : Bool :=
  f.logs.all (fun e => p.orders.any (routes e)) &&
  decide (f.logs.map (fun e => (e.key.txHash, e.key.logIndex))).Nodup &&
  decide (Unique (book p f.logs)) && decide (Unique (f.active p))

def Frame.limits (f : Frame) (p : Policy) : Bool :=
  p.orders.all fun o => permitted o (book p f.logs)

def Frame.visible (f : Frame) (past : List Key) : List Key :=
  f.logs.map Transfer.key ++ past

/-- A notification wakes up the worker. It is never a source of credits. -/
def Frame.known (f : Frame) (past : List Key) : Bool :=
  f.notices.all (f.visible past).contains

theorem notice_permutation {a b : List Key} (h : a.Perm b) (f : Frame) (past : List Key) :
    ({f with notices := a} : Frame).known past =
    ({f with notices := b} : Frame).known past :=
  h.all_eq

theorem notice_duplicate (k : Key) (f : Frame) (past : List Key) :
    ({f with notices := k :: k :: f.notices} : Frame).known past =
    ({f with notices := k :: f.notices} : Frame).known past := by
  simp only [Frame.known, Frame.visible, Frame.logs, List.all_cons, ← Bool.and_assoc,
    Bool.and_self]

theorem mem_book {p : Policy} {xs : List Transfer} {r : Posting} :
    r ∈ book p xs ↔ ∃ e ∈ xs, ∃ o ∈ p.orders, routes e o = true ∧ allocate e o = r := by
  simp only [book, List.mem_flatMap, List.mem_map, List.mem_filter, and_assoc]

theorem ready_seen {f : Frame} {p : Policy} {e : Transfer} (h : e ∈ f.ready p) :
    e ∈ f.logs := by
  obtain ⟨b, hb, he⟩ := List.mem_flatMap.mp h
  exact List.mem_flatMap.mpr ⟨b, List.mem_of_mem_take hb, he⟩

private theorem linked_height {blocks : List Block} {height parent : Nat}
    (h : linked height parent blocks = true) (i : Nat) (hi : i < blocks.length) :
    blocks[i].height = height + i + 1 := by
  induction blocks generalizing height parent i with
  | nil => contradiction
  | cons b bs ih =>
    simp only [linked, Bool.and_eq_true, beq_iff_eq] at h
    cases i with
    | zero => exact h.1.1
    | succ j =>
      rw [List.getElem_cons_succ, ih h.2, h.1.1]
      omega

/-- Prefix selection in the checker agrees with the confirmation threshold
expressed entirely in block heights. The containing block contributes one. -/
theorem ready_iff_depth {f : Frame} {p : Policy} (h : f.headers p = true) (e : Transfer) :
    e ∈ f.ready p ↔ ∃ b ∈ f.blocks, e ∈ b.transfers ∧
      b.height + p.confirmations ≤ p.anchorHeight + f.blocks.length + 1 := by
  simp only [Frame.headers, Bool.and_eq_true] at h
  have hs := h.1.1.1
  constructor
  · intro he
    obtain ⟨b, hb, ht⟩ := List.mem_flatMap.mp he
    refine ⟨b, List.mem_of_mem_take hb, ht, ?_⟩
    obtain ⟨i, hi, eq⟩ := List.mem_take_iff_getElem.mp hb
    rw [← eq, linked_height hs]
    omega
  · rintro ⟨b, hb, he, hd⟩
    refine List.mem_flatMap.mpr ⟨b, ?_, he⟩
    obtain ⟨i, hi, eq⟩ := List.mem_iff_getElem.mp hb
    rw [← eq, linked_height hs] at hd
    exact List.mem_take_iff_getElem.mpr ⟨i, by omega, eq⟩

theorem Frame.routed_unique {f : Frame} {p : Policy} (h : f.routed p = true) :
    Unique (f.active p) := by
  simp only [Frame.routed, Bool.and_eq_true, decide_eq_true_eq] at h
  exact h.2

theorem Frame.routed_allocates {f : Frame} {p : Policy} (h : f.routed p = true)
    {e : Transfer} (he : e ∈ f.ready p) :
    ∃ o ∈ p.orders, routes e o = true ∧ allocate e o ∈ f.active p := by
  simp only [Frame.routed, Bool.and_eq_true, List.all_eq_true, List.any_eq_true] at h
  obtain ⟨o, ho, hr⟩ := h.1.1.1 e (ready_seen he)
  exact ⟨o, ho, hr, mem_book.mpr ⟨e, he, o, ho, hr, rfl⟩⟩

end StablecoinLedger

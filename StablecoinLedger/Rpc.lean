import StablecoinLedger

/-!
Receipt-level evidence for two kinds of merchant credits. The original
transfer policy requires a nonzero payer. A separate mint policy permits only
the zero address as sender, disallows refunds, and retains the same journal
invariants. No user address is substituted for a mint's source.
-/

namespace StablecoinLedger.Rpc

inductive Rail where
  | payment
  | mint
  deriving DecidableEq

abbrev MintPolicy (p : Policy) : Prop :=
  p.chainId ≠ 0 ∧ p.token ≠ 0 ∧ p.confirmations ≠ 0 ∧ p.orders ≠ [] ∧
  (p.orders.map Order.id).Nodup ∧ (p.orders.map Order.deposit).Nodup ∧
  ∀ o ∈ p.orders, o.id ≠ 0 ∧ o.deposit ≠ 0 ∧ o.due ≠ 0 ∧ o.payer = 0 ∧ o.refundCap = 0

def MintValid (t : Trace) : Prop :=
  MintPolicy t.policy ∧ t.frames ≠ [] ∧ History t.policy [] [] [] t.frames

def mintProblem (t : Trace) : Option (Nat × Reason) :=
  if MintPolicy t.policy ∧ t.frames ≠ [] then inspect t.policy 0 [] [] t.frames
  else some (0, .policy)

def mintCheck (t : Trace) : Bool :=
  (mintProblem t).isNone

theorem mint_iff {t : Trace} : mintCheck t = true ↔ MintValid t := by
  unfold mintCheck mintProblem
  split
  · next h =>
    rw [MintValid, and_iff_right h.1, and_iff_right h.2]
    simp [history_iff]
  · next h =>
    simp only [MintValid, Option.isNone_some, Bool.false_eq_true, false_iff]
    exact fun good => h ⟨good.1, good.2.1⟩

theorem mintSound {t : Trace} (h : mintCheck t = true) : MintValid t := mint_iff.mp h

theorem mintComplete {t : Trace} (h : MintValid t) : mintCheck t = true := mint_iff.mpr h

def Accounted : Rail → Trace → Prop
  | .payment => Valid
  | .mint => MintValid

theorem Accounted.history {r : Rail} {t : Trace} (h : Accounted r t) :
    History t.policy [] [] [] t.frames := by
  cases r <;> exact h.2.2

/-- A direct mint cannot also satisfy the original payment policy. -/
theorem MintValid.distinct {t : Trace} (h : MintValid t) : ¬Valid t := by
  intro payment
  obtain ⟨_, _, _, ne, _, _, orders⟩ := h.1
  obtain ⟨o, member⟩ := List.exists_mem_of_ne_nil _ ne
  have regular := payment.1
  simp only [Policy.ok, Bool.and_eq_true, List.all_eq_true, bne_iff_ne] at regular
  exact (regular.2 o member).1.1.1.2 (orders o member).2.2.2.1

/-- Decimal inputs consist of the exact signed digits and the number of
fractional places. The adapter never uses floating point. -/
structure Amount where
  digits : Int
  places : Nat
  deriving DecidableEq

def Amount.units (q : Amount) (scale : Nat) : Int :=
  q.digits * 10 ^ (scale - q.places)

/-- Every admitted decimal converts to integer units without rounding. -/
theorem Amount.exact {q : Amount} {scale : Nat} (h : q.places ≤ scale) :
    q.units scale * 10 ^ q.places = q.digits * 10 ^ scale := by
  rw [Amount.units, Int.mul_assoc, ← Int.pow_add, Nat.sub_add_cancel h]

structure Invoice where
  id : Nat
  payer : Nat
  deposit : Nat
  due : Amount
  refundCap : Amount
  deriving DecidableEq

def Invoice.toOrder (scale : Nat) (o : Invoice) : Order :=
  ⟨o.id, o.payer, o.deposit, (o.due.units scale).toNat, (o.refundCap.units scale).toNat⟩

structure Entry where
  view : Nat
  key : Key
  orderId : Nat
  delta : Amount
  deriving DecidableEq

def Entry.post (scale : Nat) (e : Entry) : Posting :=
  ⟨e.key, e.orderId, e.delta.units scale⟩

structure Position where
  view : Nat
  orderId : Nat
  balance : Amount
  deriving DecidableEq

structure Log where
  txHash : Nat
  txIndex : Nat
  blockHash : Nat
  height : Nat
  index : Nat
  emitter : Nat
  topics : List Nat
  word : Option Nat
  removed : Bool
  deriving DecidableEq

structure Receipt where
  txHash : Nat
  txIndex : Nat
  blockHash : Nat
  height : Nat
  success : Bool
  logs : List Log
  deriving DecidableEq

structure Block where
  height : Nat
  hash : Nat
  parent : Nat
  transactions : List Nat
  receipts : List Receipt
  logCounts : List Nat
  deriving DecidableEq

structure Balance where
  token : Nat
  account : Nat
  height : Nat
  blockHash : Nat
  units : Nat
  deriving DecidableEq

structure View where
  ordinal : Nat
  chainId : Nat
  anchorHeight : Nat
  anchorHash : Nat
  scaleToken : Nat
  scaleBlock : Nat
  decimals : Nat
  opening : List Balance
  blocks : List Block
  wallet : List Balance
  entries : List Entry
  positions : List Position
  deriving DecidableEq

structure Capture where
  kind : Rail
  chainId : Nat
  token : Nat
  decimals : Nat
  confirmations : Nat
  anchorHeight : Nat
  anchorHash : Nat
  orders : List Invoice
  views : List View
  deriving DecidableEq

def Capture.policy (c : Capture) : Policy :=
  ⟨c.chainId, c.token, c.confirmations, c.anchorHeight, c.anchorHash,
    c.orders.map (Invoice.toOrder c.decimals)⟩

def signature : Nat := 0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef

def Log.key (chainId : Nat) (l : Log) : Key :=
  ⟨chainId, l.emitter, l.blockHash, l.txHash, l.index⟩

def Log.transfer (p : Policy) (l : Log) : Option Transfer :=
  match l.topics, l.word with
  | [sig, src, dst], some amount =>
    if l.emitter = p.token ∧ sig = signature ∧
        (src ∈ p.orders.map Order.deposit ∨ dst ∈ p.orders.map Order.deposit) then
      some ⟨l.key p.chainId, src, dst, amount⟩
    else none
  | _, _ => none

def Block.project (p : Policy) (b : Block) : StablecoinLedger.Block :=
  ⟨b.height, b.hash, b.parent, (b.receipts.flatMap Receipt.logs).filterMap (Log.transfer p)⟩

def View.project (c : Capture) (v : View) : Frame :=
  ⟨v.blocks.map (Block.project c.policy), v.wallet.map (fun w => w.units),
    [], v.entries.map (Entry.post c.decimals), v.positions.map (fun b => b.balance.units c.decimals)⟩

def Capture.trace (c : Capture) : Trace :=
  ⟨c.policy, c.views.map (View.project c)⟩

abbrev Log.OK (token : Nat) (r : Receipt) (l : Log) : Prop :=
  l.txHash = r.txHash ∧ l.txIndex = r.txIndex ∧ l.blockHash = r.blockHash ∧
  l.height = r.height ∧ l.removed = false ∧
  (l.emitter = token ∧ l.topics.head? = some signature →
    l.topics.length = 3 ∧ l.word.isSome = true ∧
    ∀ a ∈ l.topics.drop 1, a < 2 ^ 160)

abbrev Receipt.OK (token : Nat) (b : Block) (r : Receipt) : Prop :=
  r.blockHash = b.hash ∧ r.height = b.height ∧ (r.success = false → r.logs = []) ∧
  ∀ l ∈ r.logs, l.OK token r

/-- Every receipt keeps its original position even for a sparse projection
of a busy block. All transaction hashes and per-transaction log counts stay
in the proof, so no selected log can be assigned to another transaction. -/
def Block.start (b : Block) (r : Receipt) := (b.logCounts.take r.txIndex).sum

def Block.stop (b : Block) (r : Receipt) :=
  b.start r + (b.logCounts[r.txIndex]?).getD 0

/-- Full exports can check a contiguous list in one pass. Selected
positions may have gaps but must retain strict increasing order. -/
abbrev InOrder (indices : List Nat) :=
  indices = List.range indices.length ∨ indices.Pairwise (· < ·)

abbrev Block.OK (token : Nat) (b : Block) : Prop :=
  b.logCounts.length = b.transactions.length ∧
  InOrder (b.receipts.map Receipt.txIndex) ∧
  InOrder ((b.receipts.flatMap Receipt.logs).map Log.index) ∧
  (∀ r ∈ b.receipts, b.transactions[r.txIndex]? = some r.txHash ∧
    ∀ l ∈ r.logs, b.start r ≤ l.index ∧ l.index < b.stop r) ∧
  ∀ r ∈ b.receipts, r.OK token b

/-- Full coverage is reported separately. Sparse captures explicitly rely
on the importer to scan and select the relevant events. -/
def Capture.allReceipts (c : Capture) : Bool :=
  c.views.all fun v => v.blocks.all fun b =>
    b.receipts.map Receipt.txHash == b.transactions &&
    b.receipts.map (fun r => r.logs.length) == b.logCounts

/-- Count full and retained data separately, including repeated observations. -/
def Capture.counts (c : Capture) : List Nat :=
  let blocks := c.views.flatMap View.blocks
  let selected := blocks.flatMap Block.receipts
  [(blocks.map (fun b => b.transactions.length)).sum,
   (blocks.map (fun b => b.logCounts.sum)).sum,
   selected.length, (selected.map (fun r => r.logs.length)).sum]

def View.headHeight (v : View) := (v.blocks.getLast?.map Block.height).getD v.anchorHeight

def View.headHash (v : View) := (v.blocks.getLast?.map Block.hash).getD v.anchorHash

abbrev View.OK (c : Capture) (v : View) : Prop :=
  v.chainId = c.chainId ∧ v.anchorHeight = c.anchorHeight ∧ v.anchorHash = c.anchorHash ∧
  v.scaleToken = c.token ∧ v.scaleBlock = c.anchorHash ∧ v.decimals = c.decimals ∧
  ((v.blocks.flatMap Block.receipts).map Receipt.txHash).Nodup ∧ (∀ b ∈ v.blocks, b.OK c.token) ∧
  v.opening.map Balance.account = c.orders.map Invoice.deposit ∧
  (∀ w ∈ v.opening, w.token = c.token ∧ w.height = c.anchorHeight ∧
    w.blockHash = c.anchorHash ∧ w.units = 0) ∧
  v.wallet.map Balance.account = c.orders.map Invoice.deposit ∧
  (∀ w ∈ v.wallet, w.token = c.token ∧ w.height = v.headHeight ∧ w.blockHash = v.headHash) ∧
  (∀ row ∈ v.entries, row.view = v.ordinal ∧ row.delta.places ≤ c.decimals) ∧
  v.positions.map Position.orderId = c.orders.map Invoice.id ∧
  (∀ x ∈ v.positions, x.view = v.ordinal ∧ x.balance.places ≤ c.decimals)

set_option synthInstance.maxSize 512 in
instance (c : Capture) (v : View) : Decidable (v.OK c) := by
  unfold View.OK
  infer_instance

abbrev Capture.OK (c : Capture) : Prop :=
  c.decimals ≤ 18 ∧ c.views.map View.ordinal = List.range c.views.length ∧
  (∀ o ∈ c.orders, o.due.places ≤ c.decimals ∧ 0 ≤ o.due.digits ∧
    o.refundCap.places ≤ c.decimals ∧ 0 ≤ o.refundCap.digits) ∧
  (c.views.flatMap View.blocks).Pairwise (fun b d => b.hash = d.hash → b = d) ∧
  ∀ v ∈ c.views, v.OK c

/-- The proof consumes receipt identities, indexed topics, ordered header
transactions, balance reads and decimal rows as data, and redoes the projection. -/
abbrev Bound (c : Capture) (t : Trace) : Prop := c.OK ∧ c.trace = t

/-- A reconciled branch can still be waiting for payment or a refund to
reach its confirmation threshold. No pending log may close an export. -/
def closed (t : Trace) : Bool :=
  match t.frames.getLast? with
  | none => false
  | some f =>
    f.logs == f.ready t.policy &&
    t.policy.orders.all fun o =>
      (f.ready t.policy).any fun e =>
        e.sender == o.payer && e.recipient == o.deposit && e.units == o.due

theorem Bound.exact_entry {c : Capture} {t : Trace} (bound : Bound c t)
    {v : View} (hv : v ∈ c.views) {e : Entry} (he : e ∈ v.entries) :
    (e.post c.decimals).delta * 10 ^ e.delta.places = e.delta.digits * 10 ^ c.decimals := by
  obtain ⟨_, _, _, _, _, _, _, _, _, _, _, _, entries, _, _⟩ := bound.1.2.2.2.2 v hv
  exact Amount.exact (entries e he).2

private theorem Log.selected {l : Log} {p : Policy} {e : Transfer}
    (picked : l.transfer p = some e) :
    l.key p.chainId = e.key ∧ l.topics = [signature, e.sender, e.recipient] ∧
      l.word = some e.units ∧ l.emitter = p.token := by
  unfold Log.transfer at picked
  split at picked
  · rename_i sig src dst units topics word
    split at picked
    · rename_i selected
      cases picked
      exact ⟨rfl, by rw [topics, selected.2.1], word, selected.1⟩
    · contradiction
  · contradiction

/-- A selected transfer always has a successful, correctly indexed receipt,
with the exact indexed event, emitter, integer amount and block identity. -/
def Observed (c : Capture) (f : Frame) (e : Transfer) : Prop :=
  ∃ v ∈ c.views, v.project c = f ∧ ∃ b ∈ v.blocks, ∃ r ∈ b.receipts,
    b.transactions[r.txIndex]? = some r.txHash ∧ r.success = true ∧
    ∃ l ∈ r.logs, b.start r ≤ l.index ∧ l.index < b.stop r ∧
      l.txIndex = r.txIndex ∧ l.txHash = r.txHash ∧
      l.blockHash = b.hash ∧ l.height = b.height ∧ l.removed = false ∧
      l.key c.chainId = e.key ∧ l.topics = [signature, e.sender, e.recipient] ∧
      l.word = some e.units ∧ l.emitter = c.token

theorem Bound.observed {c : Capture} {t : Trace} (bound : Bound c t)
    {f : Frame} (hf : f ∈ t.frames) {e : Transfer} (he : e ∈ f.logs) :
    Observed c f e := by
  obtain ⟨ok, rfl⟩ := bound
  obtain ⟨v, hv, rfl⟩ := List.mem_map.mp hf
  obtain ⟨block, hb, evt⟩ := List.mem_flatMap.mp he
  obtain ⟨b, mem, rfl⟩ := List.mem_map.mp hb
  obtain ⟨l, log, selected⟩ := List.mem_filterMap.mp evt
  obtain ⟨r, hr, hl⟩ := List.mem_flatMap.mp log
  obtain ⟨_, _, _, _, _, _, _, blocks, _⟩ := ok.2.2.2.2 v hv
  have bh := blocks b mem
  obtain ⟨hash, height, failed, logs⟩ := bh.2.2.2.2 r hr
  obtain ⟨tx, idx, blk, n, active, _⟩ := logs l hl
  have success : r.success = true := by
    cases eq : r.success with
    | true => rfl
    | false => rw [failed eq] at hl; contradiction
  obtain ⟨atTx, range⟩ := bh.2.2.2.1 r hr
  obtain ⟨lo, hi⟩ := range l hl
  exact ⟨v, hv, rfl, b, mem, r, hr, atTx, success, l, hl, lo, hi,
    idx, tx, blk.trans hash, n.trans height, active, Log.selected selected⟩

/-- Isolate the contribution of one mined event to one order. -/
def onOrder (key : Key) (orderId : Nat) : Selector :=
  fun x i => decide (key = x ∧ orderId = i)

private theorem key_absent {key : Key} {rows : List Posting}
    (h : key ∉ rows.map Posting.key) (oid : Nat) : net (onOrder key oid) rows = 0 := by
  induction rows with
  | nil => rfl
  | cons x xs ih =>
    simp only [List.map_cons, List.mem_cons, not_or] at h
    simp [ih h.2, Posting.amount, onOrder, h.1]

theorem one_order {r : Posting} {rows : List Posting}
    (u : Unique rows) (hr : r ∈ rows) (oid : Nat) :
    net (onOrder r.key oid) rows = if oid = r.orderId then r.delta else 0 := by
  induction rows with
  | nil => contradiction
  | cons x xs ih =>
    simp only [Unique, List.map_cons, List.nodup_cons] at u
    rcases List.mem_cons.mp hr with e | h
    · subst x
      rw [net_cons, key_absent u.1]
      simp [Posting.amount, onOrder]
    · have ne : r.key ≠ x.key := by
        intro eq
        exact u.1 (eq ▸ List.mem_map_of_mem h)
      rw [net_cons, ih u.2 h]
      simp [Posting.amount, onOrder, ne]

private theorem routed_last {p : Policy} {pre : List Frame} {f : Frame}
    {past : List Key} {prior journal : List Posting}
    (h : History p past prior journal (pre ++ [f])) : f.routed p = true := by
  induction pre generalizing past prior journal with
  | nil => exact h.2.1
  | cons _ _ ih => exact ih h.2.2.2.2.2.2.2

/-- At a pending or rolled-back head, absence from the depth-qualified
prefix forces zero cumulative journal exposure on the full occurrence key. -/
theorem Accounted.uncredited {r : Rail} {t : Trace} (h : Accounted r t)
    {f : Frame} (last : t.frames.getLast? = some f) {k : Key}
    (absent : k ∉ (f.ready t.policy).map Transfer.key) :
    net (onKey k) (t.frames.flatMap Frame.batch) = 0 := by
  obtain ⟨pre, eq⟩ := List.getLast?_eq_some_iff.mp last
  have run := h.history
  rw [eq] at run ⊢
  exact (at_cut pre [] f run).absent_zero k absent

/-- A closed merchant audit witnesses each payment in its raw receipt and
shows its exact contribution to every invoice. A later refund has its own
event identity, so this credit is gross of any merchant refunds. -/
def Settled (c : Capture) (t : Trace) : Prop :=
  ∃ f, t.frames.getLast? = some f ∧ f.logs = f.ready t.policy ∧
    ∀ o ∈ t.policy.orders, ∃ e ∈ f.ready t.policy,
      Observed c f e ∧ e.sender = o.payer ∧ e.recipient = o.deposit ∧ e.units = o.due ∧
      ∀ i, net (onOrder e.key i) (t.frames.flatMap Frame.batch) =
        if i = o.id then (o.due : Int) else 0

theorem settle {c : Capture} {t : Trace} (bound : Bound c t)
    (accounted : Accounted c.kind t) (final : closed t = true) : Settled c t := by
  cases last : t.frames.getLast? with
  | none => simp [closed, last] at final
  | some f =>
    simp only [closed, last, Bool.and_eq_true, beq_iff_eq, List.all_eq_true,
      List.any_eq_true] at final
    refine ⟨f, last, final.1, ?_⟩
    intro o ho
    obtain ⟨e, he, ⟨payer, deposit⟩, due⟩ := final.2 o ho
    obtain ⟨pre, eq⟩ := List.getLast?_eq_some_iff.mp last
    have run := accounted.history
    rw [eq] at run
    have routed := routed_last run
    have hf : f ∈ t.frames := by simp [eq]
    have route : routes e o = true := by simp [routes, payer, deposit, due]
    have member : allocate e o ∈ f.active t.policy :=
      mem_book.mpr ⟨e, he, o, ho, route, rfl⟩
    refine ⟨e, he, bound.observed hf (ready_seen he), payer, deposit, due, ?_⟩
    intro i
    have amount := (at_cut pre [] f run).amounts (onOrder e.key i)
    rw [List.nil_append] at amount
    rw [eq, amount]
    simpa [allocate, deposit, due] using
      one_order (Frame.routed_unique routed) member i

/-- In the first atomic batch, each mined occurrence is represented by at
most one row. Grouping a multi-log transaction by transaction hash alone
cannot justify reusing one event key for two different checkouts. -/
theorem Accounted.first_unique {r : Rail} {t : Trace} (h : Accounted r t)
    {f : Frame} {fs : List Frame} (first : t.frames = f :: fs) : Unique f.batch := by
  have run := h.history
  rw [first] at run
  have rows := run.2.2.2.2.2.1
  have unique := Frame.routed_unique run.2.1
  simp [adjustments, minus] at rows
  rw [List.filter_eq_self.mpr (fun _ _ => rfl)] at rows
  exact (rows.symm.map Posting.key).nodup unique

end StablecoinLedger.Rpc

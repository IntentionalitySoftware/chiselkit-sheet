------------------------------ MODULE Workbook ------------------------------
EXTENDS Naturals, Sequences, FiniteSets

CONSTANTS Agents, PerAgent, Deduplicate
Requests == 1..(Agents * PerAgent)
Ids == Requests \cup {0}  \* 0 is the initial bundle load, not a client key
MaxTx == Cardinality(Requests) + 2  \* load, all keys, one extra delivery

VARIABLES sent, timeoutKey, retried, wire, phase, active, host, live, rows,
          saved, output, acks, ackImage, rid, tx
vars == <<sent, timeoutKey, retried, wire, phase, active, host, live, rows,
          saved, output, acks, ackImage, rid, tx>>
network == <<sent, timeoutKey, retried, wire>>
object == <<phase, active, host, live, rows, saved, output, acks, ackImage>>
Event(r,t) == rid' = r /\ tx' = t
Row(r,t) == [key |-> r, seq |-> t]
Frame(r,h) == [key |-> r, input |-> h]
Entry(r,t,h) == [key |-> r, seq |-> t, input |-> h]
Image(j) == [i \in 1..Len(j) |-> Frame(j[i].key,j[i].input)]
Stored(r) == \E i \in 1..Len(rows): rows[i].key = r
Saved(r) == {s \in saved: s[Len(s)].key = r}
Admitted(r) == (r-1) % PerAgent = 0 \/ Stored(r-1)
Prefix(a,b) == Len(a) <= Len(b) /\ \A i \in 1..Len(a): a[i] = b[i]

Init ==
  /\ sent = {} /\ timeoutKey = 0 /\ retried = FALSE
  /\ wire = [r \in Requests |-> 0]
  /\ phase = "cold" /\ active = 0 /\ host = 0 /\ live = <<>> /\ rows = <<>>
  /\ saved = {} /\ output = <<>> /\ acks = {} /\ ackImage = <<>> /\ rid = 0 /\ tx = 0

\* A caller can have a message on the wire while another agent is served.
\* One logical key times out once; its first copy need not have finished.
Send(r) ==
  /\ (r \notin sent /\ Admitted(r)) \/ (timeoutKey = r /\ ~retried)
  /\ sent' = sent \cup {r} /\ retried' = (retried \/ r \in sent)
  /\ wire' = [wire EXCEPT ![r] = @ + 1] /\ Event(r,0)
  /\ UNCHANGED <<timeoutKey, object>>

Timeout(r) ==
  /\ r \in sent /\ timeoutKey = 0 /\ timeoutKey' = r /\ Event(r,0)
  /\ UNCHANGED <<sent, retried, wire, object>>

\* FacadeObject.open -> Facade::load, including the load's clock/seed.
\* From "load": the load's transactionSync failed; nothing is durable, and the
\* next request's open loads again with freshly sampled load inputs.
LoadApply ==
  /\ phase \in {"cold","load"} /\ rows = <<>>
  /\ host' \in IF phase = "cold" THEN {host} ELSE 0..1
  /\ live' = <<Frame(0,host')>> /\ phase' = "load" /\ Event(0,1)
  /\ UNCHANGED <<network, active, rows, saved, output, acks, ackImage>>

\* FacadeObject.commit(always=true), SQLite transactionSync.
LoadAppend ==
  /\ phase = "load" /\ rows' = <<Entry(0,Len(live),host)>> /\ phase' = "idle"
  /\ Event(0,Len(live)) /\ UNCHANGED <<network, active, host, live, saved, output, acks, ackImage>>

\* Successful mutating Facade::call -> apply_semantic_patch_journaled.
\* No other handler can mutate the workbook until this synchronous call returns.
Apply(r) ==
  /\ phase = "idle" /\ wire[r] > 0 /\ Saved(r) = {}
  /\ wire' = [wire EXCEPT ![r] = @ - 1]
  /\ phase' = "applied" /\ active' = r /\ live' = Append(live,Frame(r,host))
  /\ output' = live'
  /\ Event(r,Len(live)+1)
  /\ UNCHANGED <<sent, timeoutKey, retried, host, rows, saved, acks, ackImage>>

\* The durable effect of committing the applied write: row, and receipt in M7.
Commit ==
  /\ rows' = Append(rows,Entry(active,Len(live),host))
  /\ saved' = IF Deduplicate THEN saved \cup {output} ELSE saved

\* FacadeObject.commit(always=false): durable row and optional digest are atomic.
JournalAppend ==
  /\ phase = "applied" /\ Commit
  /\ phase' = "reply" /\ Event(active,Len(live))
  /\ UNCHANGED <<network, active, host, live, output, acks, ackImage>>

\* Only in the reference repair: consult a durable, workbook-scoped receipt.
Reuse(r) ==
  /\ phase = "idle" /\ wire[r] > 0 /\ Saved(r) /= {}
  /\ wire' = [wire EXCEPT ![r] = @ - 1]
  /\ active' = r /\ phase' = "reply"
  /\ output' = CHOOSE s \in Saved(r): TRUE
  /\ Event(r,Len(output'))
  /\ UNCHANGED <<sent, timeoutKey, retried, host, live, rows, saved, acks, ackImage>>

\* Handler hands success to its transport, not necessarily received by the agent.
Ack ==
  /\ phase = "reply"
  /\ Event(active,Len(output)) /\ acks' = acks \cup {Row(active,Len(output))}
  /\ output' = <<>>
  /\ ackImage' = live /\ phase' = "idle" /\ active' = 0
  /\ UNCHANGED <<network, host, live, rows, saved>>

\* Confirmed process loss, including apply-before-transaction and commit-before-ack.
\* From "applied" the commit may already have landed before its JournalAppend
\* line was written: no host commits and logs atomically. The next Restart head
\* tells the two branches apart.
\* In-process eviction and a failed transactionSync are Evict and Abort below.
Crash ==
  /\ phase /= "cold" /\ phase' = "cold" /\ live' = <<>> /\ active' = 0
  /\ host' = 1-host /\ output' = <<>> /\ Event(0,0) /\ UNCHANGED <<network, acks, ackImage>>
  /\ \/ UNCHANGED <<rows, saved>>
     \/ phase = "applied" /\ Commit

\* M9: FacadeObject.open loads the newest snapshot and replays only the journal
\* rows after it. Rows are append-only and a snapshot is taken only of a
\* committed head (Snapshot below), so the newest snapshot covers some journal
\* prefix k; its stored parts may be damaged (ok = FALSE), and nothing logs that.
\* The reopen may meet any such snapshot. It counts only if replaying it
\* reproduces its stored value digest (Usable); otherwise the object falls back
\* to the full replay of M6.
Suffix(k) == [i \in 1..(Len(rows)-k) |-> Frame(rows[k+i].key,rows[k+i].input)]
Damaged(img) == [i \in 1..Len(img) |-> Frame(img[i].key,1-img[i].input)]
Restored(k,ok) == IF ok THEN Image(SubSeq(rows,1,k)) ELSE Damaged(Image(SubSeq(rows,1,k)))
Usable(k,ok) == Restored(k,ok) = Image(SubSeq(rows,1,k))
Replay ==
  /\ \E k \in 0..Len(rows), ok \in BOOLEAN:
       \/ Usable(k,ok) /\ live' = Restored(k,ok) \o Suffix(k)
       \/ ~Usable(k,ok) /\ live' = Image(rows)
  /\ phase' = "idle" /\ Event(0,Len(rows))

\* After a confirmed process stop (Crash).
ColdRestart ==
  /\ phase = "cold" /\ Len(rows) > 0 /\ Replay
  /\ UNCHANGED <<network, active, host, rows, saved, output, acks, ackImage>>

\* In-process loss of this.facade with no write in flight, then the lazy reopen
\* on the next request: workerd evicts an idle object, or a read, receipt lookup
\* or rejected call threw and fetch dropped the facade. No process stops, so the
\* driver logs no Crash; the product logs only the reopen. Later edits may sample
\* different host inputs.
Evict ==
  /\ phase = "idle" /\ Replay /\ host' \in 0..1
  /\ UNCHANGED <<network, active, rows, saved, output, acks, ackImage>>

\* FacadeObject.commit: transactionSync threw after Apply. Nothing became durable;
\* fetch drops the speculative facade and answers with an error, never an Ack.
\* The next request reopens from SQLite. No process stops.
Abort ==
  /\ phase = "applied" /\ Replay /\ host' \in 0..1
  /\ active' = 0 /\ output' = <<>>
  /\ UNCHANGED <<network, rows, saved, acks, ackImage>>

\* M9: checkpoint the committed image (parts under the row limit, with its value
\* digest) in one SQLite transaction. Journal rows and receipts are kept, so
\* exactly-once is unchanged. Only a committed head may be checkpointed; which
\* checkpoint a later reopen meets is chosen in Replay.
Snapshot ==
  /\ phase \in {"idle","reply"} /\ Len(live) = Len(rows) /\ Len(rows) > 0
  /\ Event(0,Len(live))
  /\ UNCHANGED <<network, object>>

\* The product logs every reopen with existing rows as Restart; the cause is
\* not observable, so a trace's Restart may be any of the three.
Causes == {"crash", "evict", "abort"}
Restart(cause) ==
  CASE cause = "crash" -> ColdRestart
    [] cause = "evict" -> Evict
    [] cause = "abort" -> Abort

Next ==
  \/ \E r \in Requests: Send(r)
  \/ \E r \in Requests: Timeout(r)
  \/ LoadApply \/ LoadAppend
  \/ \E r \in Requests: Apply(r)
  \/ JournalAppend
  \/ \E r \in Requests: Reuse(r)
  \/ Ack \/ Crash \/ \E c \in Causes: Restart(c)
  \/ Snapshot

Spec == Init /\ [][Next]_vars

TypeOK ==
  /\ sent \subseteq Requests /\ timeoutKey \in Ids /\ retried \in BOOLEAN
  /\ wire \in [Requests -> 0..2]
  /\ phase \in {"cold","load","idle","applied","reply"} /\ active \in Ids
  /\ Len(rows) <= MaxTx /\ Len(live) <= MaxTx /\ Len(ackImage) <= MaxTx
  /\ host \in 0..1
  /\ \A i \in 1..Len(rows): rows[i] \in [key: Ids, seq: 1..MaxTx, input: 0..1]
  /\ \A i \in 1..Len(live): live[i] \in [key: Ids, input: 0..1]
  /\ \A i \in 1..Len(ackImage): ackImage[i] \in [key: Ids, input: 0..1]
  /\ acks \subseteq [key: Requests, seq: 1..MaxTx]
  /\ Len(output) <= MaxTx
  /\ \A s \in saved: Len(s) \in 2..MaxTx
  /\ rid \in Ids /\ tx \in 0..MaxTx

NoLostUpdate ==
  \A a \in acks: a.seq \in 1..Len(rows) /\ rows[a.seq].key = a.key

\* A receipt encodes (logical key, original tx, original result). The result
\* is abstracted by the entire deterministic input prefix at its computation.
ReceiptAtomic ==
  /\ \A r \in Requests: Cardinality(Saved(r)) = (IF Deduplicate /\ Stored(r) THEN 1 ELSE 0)
  /\ \A s \in saved: Prefix(s,Image(rows))
  /\ phase = "reply" => Len(output) > 1 /\ output[Len(output)].key = active
                        /\ Prefix(output,Image(rows))

ExactlyOnceApply ==
  \A i,j \in 1..Len(rows): i /= j => rows[i].key /= rows[j].key

ReplayEqualsLive ==
  /\ Prefix(ackImage,Image(rows))
  /\ CASE phase = "cold" -> live = <<>>
       [] phase \in {"load","applied"} -> live = Append(Image(rows),Frame(active,host))
       [] OTHER -> live = Image(rows)

MonotonicTx ==
  \A i \in 1..Len(rows): rows[i].seq = i /\ ((rows[i].key = 0) = (i = 1))

AppendOnly == [][Prefix(rows,rows')]_vars
\* No scheduling fairness required: once acknowledged, already durable.
AckDurable == \A r \in Requests:
  (\E a \in acks: a.key = r) ~> Stored(r)
=============================================================================

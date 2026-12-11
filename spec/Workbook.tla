------------------------------ MODULE Workbook ------------------------------
EXTENDS Naturals, Sequences, FiniteSets

CONSTANTS Agents, PerAgent, Deduplicate
Requests == 1..(Agents * PerAgent)
Ids == Requests \cup {0}  \* 0 is the initial bundle load, not a client key
MaxTx == Cardinality(Requests) + 2  \* load, all keys, one extra delivery

VARIABLES sent, timeoutKey, retried, wire, phase, active, live, rows,
          receipts, ackImage, rid, tx
vars == <<sent, timeoutKey, retried, wire, phase, active, live, rows,
          receipts, ackImage, rid, tx>>
network == <<sent, timeoutKey, retried, wire>>
object == <<phase, active, live, rows, receipts, ackImage>>
Event(r,t) == rid' = r /\ tx' = t
Row(r,t) == [key |-> r, seq |-> t]
Image(j) == [i \in 1..Len(j) |-> j[i].key]
Stored(r) == \E i \in 1..Len(rows): rows[i].key = r
Admitted(r) == (r-1) % PerAgent = 0 \/ Stored(r-1)
Prefix(a,b) == Len(a) <= Len(b) /\ \A i \in 1..Len(a): a[i] = b[i]

Init ==
  /\ sent = {} /\ timeoutKey = 0 /\ retried = FALSE
  /\ wire = [r \in Requests |-> 0]
  /\ phase = "cold" /\ active = 0 /\ live = <<>> /\ rows = <<>>
  /\ receipts = {} /\ ackImage = <<>> /\ rid = 0 /\ tx = 0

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
LoadApply ==
  /\ phase = "cold" /\ rows = <<>> /\ live' = <<0>>
  /\ phase' = "load" /\ Event(0,1)
  /\ UNCHANGED <<network, active, rows, receipts, ackImage>>

\* FacadeObject.commit(always=true), SQLite transactionSync.
LoadAppend ==
  /\ phase = "load" /\ rows' = <<Row(0,Len(live))>> /\ phase' = "idle"
  /\ Event(0,Len(live)) /\ UNCHANGED <<network, active, live, receipts, ackImage>>

\* Successful mutating Facade::call -> apply_semantic_patch_journaled.
\* No other handler can mutate the workbook until this synchronous call returns.
Apply(r) ==
  /\ phase = "idle" /\ wire[r] > 0 /\ ~(Deduplicate /\ Stored(r))
  /\ wire' = [wire EXCEPT ![r] = @ - 1]
  /\ phase' = "applied" /\ active' = r /\ live' = Append(live,r)
  /\ Event(r,Len(live)+1)
  /\ UNCHANGED <<sent, timeoutKey, retried, rows, receipts, ackImage>>

\* FacadeObject.commit(always=false): durable row and optional digest are atomic.
JournalAppend ==
  /\ phase = "applied" /\ rows' = Append(rows,Row(active,Len(live)))
  /\ phase' = "reply" /\ Event(active,Len(live))
  /\ UNCHANGED <<network, active, live, receipts, ackImage>>

\* Only in the reference repair: consult a durable, workbook-scoped receipt.
Reuse(r) ==
  /\ Deduplicate /\ phase = "idle" /\ wire[r] > 0 /\ Stored(r)
  /\ wire' = [wire EXCEPT ![r] = @ - 1]
  /\ active' = r /\ phase' = "reply"
  /\ Event(r,CHOOSE i \in 1..Len(rows): rows[i].key = r)
  /\ UNCHANGED <<sent, timeoutKey, retried, live, rows, receipts, ackImage>>

\* Handler hands success to its transport, not necessarily received by the agent.
Ack ==
  /\ phase = "reply"
  /\ LET t == IF Deduplicate THEN CHOOSE i \in 1..Len(rows): rows[i].key = active
                             ELSE Len(live)
     IN /\ Event(active,t) /\ receipts' = receipts \cup {Row(active,t)}
  /\ ackImage' = live /\ phase' = "idle" /\ active' = 0
  /\ UNCHANGED <<network, live, rows>>

\* Eviction/process loss, including apply-before-transaction and commit-before-ack.
\* Failed transactionSync clears this.facade; speculative memory isn't durable.
Crash ==
  /\ phase /= "cold" /\ phase' = "cold" /\ live' = <<>> /\ active' = 0
  /\ Event(0,0) /\ UNCHANGED <<network, rows, receipts, ackImage>>

\* FacadeObject.open SELECT ... ORDER BY seq -> Facade::restore. No snapshot in M6.
Restart ==
  /\ phase = "cold" /\ Len(rows) > 0 /\ live' = Image(rows)
  /\ phase' = "idle" /\ Event(0,Len(rows))
  /\ UNCHANGED <<network, active, rows, receipts, ackImage>>

Next ==
  \/ \E r \in Requests: Send(r)
  \/ \E r \in Requests: Timeout(r)
  \/ LoadApply \/ LoadAppend
  \/ \E r \in Requests: Apply(r)
  \/ JournalAppend
  \/ \E r \in Requests: Reuse(r)
  \/ Ack \/ Crash \/ Restart

Spec == Init /\ [][Next]_vars

TypeOK ==
  /\ sent \subseteq Requests /\ timeoutKey \in Ids /\ retried \in BOOLEAN
  /\ wire \in [Requests -> 0..2]
  /\ phase \in {"cold","load","idle","applied","reply"} /\ active \in Ids
  /\ Len(rows) <= MaxTx /\ Len(live) <= MaxTx /\ Len(ackImage) <= MaxTx
  /\ \A i \in 1..Len(rows): rows[i] \in [key: Ids, seq: 1..MaxTx]
  /\ \A i \in 1..Len(live): live[i] \in Ids
  /\ receipts \subseteq [key: Requests, seq: 1..MaxTx]
  /\ rid \in Ids /\ tx \in 0..MaxTx

NoLostUpdate ==
  \A a \in receipts: a.seq \in 1..Len(rows) /\ rows[a.seq] = a

ExactlyOnceApply ==
  \A i,j \in 1..Len(rows): i /= j => rows[i].key /= rows[j].key

ReplayEqualsLive ==
  /\ Prefix(ackImage,Image(rows))
  /\ CASE phase = "cold" -> live = <<>>
       [] phase \in {"load","applied"} -> live = Append(Image(rows),active)
       [] OTHER -> live = Image(rows)

MonotonicTx ==
  \A i \in 1..Len(rows): rows[i].seq = i /\ ((rows[i].key = 0) = (i = 1))

AppendOnly == [][Prefix(rows,rows')]_vars
\* No scheduling fairness required: once acknowledged, already durable.
AckDurable == \A r \in Requests:
  (\E a \in receipts: a.key = r) ~> Stored(r)
=============================================================================

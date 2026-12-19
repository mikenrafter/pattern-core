# Traits

A trait is a property that a family of patterns shares, where no single pattern says it all. A
pattern holds a trait through a `trait:<name>` tag. Every trait is listed in
`pattern_core/traits.json`, and loading fails on a tag that names an unknown trait.
`pattern-core list --trait <name>` shows the patterns that hold one.

## caller-context: minimum necessary caller context

How much a caller must know to use the code correctly: a call order, a cleanup duty, or a follow-up
call the callee could have owned. Less is better. Rust's `Drop` asks the caller to know nothing; Zig's
`defer` asks every call site to remember.

The owner's words (2026-12-18), on adopting it: "This is something that would go inside of pattern
core, possibly, though it is less a specific pattern and more a family of patterns. It's a trait that
a pattern may hold, where, in one particular example, we had constructed a feature as a series of
handlers that all needed to be called correctly by the invoker, rather than a base class that was
interfaced with by the collars in a simple manner. This drastically increased the size of the
abstraction in the interface and made the collars need to know a large amount in order to use it
without problem."

Patterns holding it:

- `dart.listener-registration`: `addListener` leaves every caller a matching `removeListener` to
  remember.

Candidates not yet written as patterns: a series of handlers the invoker must call in order, an
`init`/`dispose` pair without an owner, and a required follow-up call after a constructor. mstack's
structure concern scores the same idea as p80 caller knowledge.

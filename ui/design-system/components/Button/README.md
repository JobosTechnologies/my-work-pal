# Button

Buttons start an action: send, hold, call, add.

- `mwp-btn mwp-btn--primary`: the one action we want next. One per view.
- `mwp-btn--secondary`: the safe alternative beside a primary (Hold next to Approve & send).
- `mwp-btn--ghost`: low-stakes actions such as Cancel.
- `mwp-btn--danger`: an action that can't be undone (Turn off, which cancels waiting changes). Never the primary: put the safe `mwp-btn--secondary` first and give it the focus.
- `mwp-btn--inverse`: compact actions inside a card list, such as Add job.
- `mwp-btn--pill` for buttons that stand alone in a card (Call now, Add job). Square-cornered (12px) for buttons in an action row.
- `mwp-btn--sm` gives a 32px height for list rows.

Labels are verbs, two words where possible. An icon goes before the label, never alone. While an action runs, set `disabled` and change the label ("Sending…").

The consumer provides the `<button>` element, the label and any icon SVG.

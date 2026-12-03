# Composer

The composer is where the owner types or speaks a request to WorkPal.

It holds a two-line textarea, an attach button on the left, and mic and send on the right. The send button is the view's amber action while the composer has text. On focus the border turns `amber-border` and `shadow-focus` glows around it.

- Placeholder: "Ask anything...". Never a long instruction.
- Enter sends, Shift+Enter adds a line. The textarea grows to six lines, then scrolls.
- Every icon button carries an `aria-label`.
- Place QuickAction chips directly under it, 16px apart.

The consumer provides submit handling, the mic behaviour and file attachment.

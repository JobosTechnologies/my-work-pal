# StatusBar

The status bar tells the owner, in one line, how WorkPal is set to reach them.

Three items: the phone line state with its number, quiet hours, and the time of the morning briefing call. It sits under the QuickAction row on the home screen.

- Each item is a link to its setting.
- When the line is off, the first item reads "Phone line off" with no dot.
- Use `role="status"` so screen readers announce changes.

The consumer provides the line state, number, quiet hours and briefing time.

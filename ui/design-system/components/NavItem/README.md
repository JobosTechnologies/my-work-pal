# NavItem

Nav items move the owner between the app's main areas from the sidebar.

Wrap them in `mwp-nav` on `surface-000`. Each item is an icon plus a one- or two-word label. The current page gets `aria-current="page"`, which fills it with `surface-selected` and turns its icon amber.

- Order: New, Jobs, Library, Client messages, Connected apps, Vault, Contacts.
- A count badge appears only when something waits on the owner, such as unread client messages.
- Chat history sits below the main items under an uppercase CHATS label, grouped by Today and Yesterday.

The consumer provides routing, the active state and the counts.

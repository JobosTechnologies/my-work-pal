# Badge

Badges label state: demo data, items waiting, and whether the phone line is live.

- `mwp-badge--sample`: shown next to the logo while an account runs on sample data. Remove it the moment real data connects.
- `mwp-badge--count`: number of items waiting on the owner (Client messages, Needs your approval). Hide it at zero. Give it an `aria-label` such as "1 waiting".
- `mwp-badge--live` with `mwp-dot`: the line is answering now. Always pair the dot with words.
- Plain `mwp-badge`: neutral metadata such as job cadence.

The consumer provides the text and, for counts, the accessible label.

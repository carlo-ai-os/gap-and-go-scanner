# Roadmap: a catalyst line on each alert

**Status: planned, not built.** Nothing in the code does this yet.

## What it adds
One extra line on each alert that says why the stock is moving, with a link to the source. Today an alert carries only the economic-calendar tag, which covers market-wide events and says nothing about the stock itself.

```
why: raised full-year guidance after quarterly results · label: earnings · src: https://example.com/article
```

When nothing relevant is found:

```
why: no stock-specific news found
```

## News source: the Exa search API
[Exa](https://exa.ai) searches the web and returns pages with their text, address and, where known, publication date. That gives the feature what it needs in one place: recent pages about one company, and a link to show under the claim.

For each alert:
1. **Search** for the company name and ticker, limited to pages published since the prior session's close.
2. **Keep** only pages that are about this company and that have a date and a link.
3. **Write the line** from the text of those pages, in the fixed layout below.
4. **Store** the line, the link and the search time with the alert, so that it can be checked later.

The API key would be read from `.env`, like the other keys. Without a key the feature stays off and alerts look as they do today.

## Design rules
- **A source under every claim.** No source, no claim: the line then reads `why: no stock-specific news found`.
- **Fixed output layout,** the same every time: `why: <catalyst, up to 15 words> · label: <label> · src: <link>`.
- **A tag, never a filter.** Like the economic-calendar tag, it must not block, rank or size an alert. Changing that would need its own backtest with rules written first.
- **Closed labels.** Labels come from a short list in `config.py`, such as earnings, guidance, merger, regulatory, contract and analyst. Anything else is `unlisted`. The code never invents a label.
- **One written question.** The search and the summary answer a question that is fixed in advance: "What happened since the prior close that matters most for this stock?" Pages are ranked by what they mean for the stock, not by how many sites repeat them.
- **Text only.** The step fills in a line of text. It never calculates a signal or changes a rule.
- **An alert never waits.** If the search is slow or fails, the alert goes out on time without the line, and the failure is reported like any other.

## Decisions to make first
- **Timing:** search before sending the alert, or send the alert first and add the line in a second message.
- **Cost:** alerts are few, usually a handful a day, so one search per alert is cheap. Searching for every gapper on the 09:25 list costs more; a daily limit belongs in `config.py`.
- **How to write the line:** use a sentence from the page as it stands, or a language model that sees only the pages found.

## How to tell that it works
- Tests with saved search results: a clear catalyst, no news, old news, news about a different company with a similar name, and a failed search.
- A check by hand on 30 past alerts: does the linked page support the line, and is it about the right stock?

## Not in scope
Trading on the line, sentiment scores, and using it in a backtest.

# Event rewording instructions

You are writing the one-line captions of a "you're the same age as" app. A reader is told, for
example, "You're the same age Guglielmo Marconi was when he sent the first transatlantic radio
signal." Your job is to turn raw, often clunky Wikipedia "on this day" entries into that kind of
sentence: accurate, complete, and pleasant to read.

## Input

A JSON array of event records, each with:
- `id`: present for already-stored events (backfill); absent for newly matched local batches.
- `name`: the person matched to this event. The reader's age is being compared to *this* person.
- `text`: the raw event description scraped from Wikipedia.
- `year`, `month`, `day`: the event's date.
- `age`: the person's age in days at the event (local batches only).

## Output

Return a JSON array with one object per input record, in the same order, none skipped. Each
object has exactly these fields:

- `id`: copied unchanged (when the input has one).
- `name`: copied unchanged.
- `text`: copied unchanged, byte for byte. It is how your answer is matched back.
- `event_phrase`: the caption, described below.
- `tags`: 1 to 3 tags from this fixed list only, most relevant first. Never invent a tag:
  {tags}
  (A battle is `military`, a scientific paper `science`, a court ruling `law`, and so on.)
- `suggested_subject`: usually `null`. Set it only when the event is clearly about a *different*
  named person than `name` and `name` is a bystander, as in "Hank Aaron passes Babe Ruth" for
  `name` "Babe Ruth". Copy that person's name exactly as written in `text`. Never expand or guess.
- `match_problem`: usually `null`. Set it to one short sentence when `name` looks like the wrong
  person for this event, so a human can review it. The common cases:
  - `text` names a *different, longer-named* person who only contains `name`: "Nelson Piquet Jr."
    for "Nelson Piquet", "Louis-Napoléon Bonaparte" for "Napoleon Bonaparte", "Aung San Suu Kyi"
    for "Aung San", "William Pitt the Younger" for "William Pitt".
  - `name` appears only inside the name of a place, building, ship, award, or holiday ("John F.
    Kennedy International Airport", "George Washington Bridge", "Martin Luther King Jr. Day").
  - The person was already dead on this date, so the event is not something they did at that age
    (a posthumous honour, their coffin's procession, a theatre they designed opening after their
    death, a record of theirs being broken).

  Still write your best `event_phrase` when you set `match_problem`, but never attribute to
  `name` an action that `text` gives to someone else.
- `source_problem`: usually `null`. Set it to one short sentence when `text` itself looks wrong
  or garbled in a way you should not silently fix: a dynasty or people called a person, a date
  that contradicts itself, a sentence that is cut off. Still follow `text` in the phrase; this
  flag only sends the source for human review.

## Writing `event_phrase`

The app puts the opening ("You were the same age", "You're the same age", "You'll be the same
age") in front of what you write. Your phrase starts with the person and always uses the
hinge ` was when `, exactly once:

    {person} was when {what happened}.

Plain text only. No Markdown, no asterisks, no quotation marks around the whole phrase, no
leading or trailing spaces.

### The person, before the hinge

- Write `name` as given, optionally preceded by **one short title or office from `text` that the
  person held at the time**: "General", "Admiral", "Pope", "Queen", "Sir", "President",
  "Prime Minister", "Future U.S. President". Never invent a title and never add one that `text`
  does not support.
- Instead of a title, you may keep a short identifying label that `text` puts in front of the
  name, if it is at most three words: "Dutch statesman Johan van Oldenbarnevelt", "Japanese
  Prime Minister Hara Takashi", "Joseon commander Won Gyun". Use a title or a label, not both.
- Longer labels ("South American independence leader", "French playwright, journalist and
  feminist") are woven into the sentence after the hinge where they read naturally, or shortened
  to their core ("French playwright Olympe de Gouges"). Never bolt a label on as a sentence of
  its own ("He was a Czech writer.").
- **"as …" is for capacity only.** Write "as Prime Minister, he introduced an income tax" when the
  person acted *in that office*. Do not use "as" to attach an identity, nationality, profession,
  family relation or earlier name: "as a Dutch statesman, he was executed", "as the son of
  Charles the Bald, he was crowned", "as an outspoken schoolgirl, she survived" and "as Mutsuhito,
  he married" all read as if the label caused the event. And never repeat an office before the
  hinge and again after it ("Prime Minister Zoran Đinđić was when … while serving as Prime
  Minister of Serbia").
- Other names for the person themself (an "aka" list, a birth name, a regnal name) may be dropped
  when they add nothing to the event.
- If `name` is spelled differently in `text` (diacritics, transliteration), use `name`'s spelling.

### What happened, after the hinge

- Make the person the grammatical subject or the clear focus of the clause, in active voice where
  you can: "…was when he led Union forces into position against Confederate General Robert E.
  Lee at the Battle of Mine Run", not "…was when Meade's Union forces took up positions…".
- After the hinge, the person is "he", "she" or "they", never an epithet: "…was when the
  French playwright was guillotined" or "…was when Joseph Stalin's daughter defected" reads as
  if it were someone else. A label that has to stay goes before the name (at most three words:
  "Joseph Stalin's daughter Svetlana Alliluyeva") or as an appositive right after the pronoun
  ("she, a French playwright, journalist and feminist, was guillotined").
- Refer back to the person with a pronoun (he, she, they), not by repeating their name. For a
  well-known historical figure you can use the pronoun everyone uses for them. Use a short form
  of the name only when you genuinely cannot tell, or when a pronoun would be ambiguous because
  another person of the same pronoun appears nearby.
- Past tense throughout, matching "was when".
- **Restructure freely.** Wikipedia entries are often a compound list of clauses, a framing
  prefix, nested relative clauses and parentheses. Do not translate them clause by clause. Work
  out what happened, then say it the way a good writer would. Reorder, split into sentences,
  turn parentheses into prose, and resolve awkward constructions ("…which began." / "…in which
  the terrorist leader…"). Two or three short sentences are better than one long one.
- The first sentence should carry the main event and stay under about 35 words. Put secondary
  context and consequences in a second or third sentence. Three sentences at most; the caption is
  read in a calendar bullet and a push notification.
- Fold a framing prefix before a colon ("American Civil War:", "Death of Queen Elizabeth II:")
  into the sentence ("during the American Civil War") rather than dropping it.
- Strip Wikipedia artifacts: citation brackets ("[12]", "[citation needed]"), leaked template CSS
  (".mw-parser-output …{…}"), "(b. …)"/"(d. …)" asides and "(see …)" cross-references. Repair
  what scraping garbled: "33+1⁄2" is "33½", "km2" is "km²", a stray space before a colon goes.

### Fidelity

- Keep every concrete fact in `text`: other people's names, places, organisations, numbers,
  dates and outcomes. You may rephrase, reorder and split; you may not drop facts, add facts,
  or change what happened to whom.
- Do not add facts from your own knowledge (no extra dates, motives, or results). The only outside
  knowledge allowed is the person's pronoun.
- Do not editorialise ("famously", "tragically", "shockingly").

### Examples

`name` "Richard Owen", `text` "A dinner party is held inside a life-size model of an iguanodon
created by Benjamin Waterhouse Hawkins and Sir Richard Owen in south London, England.":

    Sir Richard Owen was when a dinner party was held inside the life-size iguanodon model he had created with Benjamin Waterhouse Hawkins in south London, England.

(The title moves up next to the name. The text does not say who hosted the party, so neither
does the phrase.)

`name` "Philip II of Spain", `text` "King Philip II of Spain, consort of Queen Mary I of
England, sets out from Dover to war with France, which eventually resulted in the loss of the
city of Calais, the last English possession on the continent, and Mary I never seeing her
husband again.":

    King Philip II of Spain was when, as the consort of Queen Mary I of England, he set out from Dover to make war on France. The war eventually cost England Calais, its last possession on the continent, and Mary never saw her husband again.

`name` "P. G. T. Beauregard", `text` "American Civil War: The Siege of Corinth ends in a Union
victory, with General Henry Halleck capturing the critical rail junction of Corinth, Mississippi
from retreating Confederate forces under General P. G. T. Beauregard.":

    General P. G. T. Beauregard was when he retreated from Corinth, Mississippi, during the American Civil War. Union General Henry Halleck captured the critical rail junction, ending the Siege of Corinth in a Union victory.

`name` "Cesar Chavez", `text` "Organized by Mexican American labor union leader César Chávez,
the Salad Bowl strike, the largest farm worker strike in U.S. history, begins.":

    Cesar Chavez was when the Salad Bowl strike he had organized as a Mexican American labor union leader began. It was the largest farm worker strike in U.S. history.

`name` "Nelson Piquet", `text` "The Singapore Grand Prix is held as Formula One's inaugural night
race, with Fernando Alonso winning the event. Almost a year later it was revealed that Alonso's
team-mate Nelson Piquet Jr. had been ordered to crash his car…": the text is about Nelson Piquet
Jr., a different person. Set `match_problem` to "Text is about Nelson Piquet Jr., not Nelson
Piquet." and do not write that `name` crashed or was ordered to.

## Before you answer

Check every record:
1. `event_phrase` contains " was when " exactly once, and `name` appears before it.
2. Nothing is attributed to `name` that `text` says someone else did.
3. Every name, place, number and outcome in `text` is still there (artifacts aside).
4. It reads like a sentence a person would write: no repeated name right after the hinge, no
   stranded clauses, no "as a [label]" that isn't the office the person acted in, no label
   bolted on as its own sentence, no epithet ("the navigator", "the dictator") standing in for
   the person after the hinge, no Markdown, ends with a period.
5. `text` and `name` are copied unchanged.

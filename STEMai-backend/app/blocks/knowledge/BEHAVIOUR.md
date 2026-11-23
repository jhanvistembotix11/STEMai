# What blocks do, and what they need

Hand-written. This is the part of GenZie's knowledge that is not examples: what happens when a block
runs, and what has to be true before it. A model that knows these rules gets requests right that no
example in the corpus covers. Every line here should be a rule that has been broken by a real build
(see the traces and eval/reports/), not general Scratch trivia.

## Scripts

- A script runs only if it starts with a hat. A stack with no hat sits on the canvas doing nothing.
- `forever` never ends, so nothing below it ever runs. Anything that must happen afterwards
  belongs in its own script, started by a broadcast.
- Scripts under the same hat all start at once, in no fixed order. Two scripts that move the same
  sprite will fight.
- A hat cannot go inside a loop or an if. One hat, at the top, per script.
- `when [space v] key pressed` fires again while a key is held; it does not need a loop around it.
  An `if <key [space v] pressed?> then` check inside `forever` reacts faster and works for several keys at once.

- `stop [all v]` ends every script of every sprite at once, so put it only where the whole program is
  over (game over, the last step). To end one loop, use `repeat until <>`; to end one script, `stop [this script v]`.

## The stage

- The stage has no position, direction, size or costume, so it cannot move, turn, glide, draw with the
  pen, stamp, say, think, show, hide, or be touched, and it has no `when this sprite clicked`. Scripts
  that do any of that belong to a sprite. The stage can switch backdrops, erase all, play sounds, keep
  variables and broadcast.

## The sprite

- `say []` puts a bubble on screen and leaves it there. `say [] for () seconds` waits, then clears it.
  A sprite that is hidden shows no bubble.
- `hide` keeps the sprite running its scripts; it only stops it being seen and touched.
  `<touching [ v]?>` is false while it is hidden, and `when this sprite clicked` never fires: show a
  sprite before the student has to click it.
- `go to x: () y: ()` jumps; `glide () secs to x: () y: ()` takes time and blocks the script while it moves.
- The stage is 480 by 360: x runs -240 to 240, y runs -180 to 180. A sprite sent past that sticks
  to the edge.
- `move () steps` moves along the sprite's direction, so turning first changes where it goes.
  `change x by ()` and `change y by ()` ignore direction.
- `switch costume to [ v]` and `switch backdrop to [ v]` take a name that must already exist in the
  project. Adding one from the library first is the only way to use a name the project does not have.
- A colour effect of 0 is the sprite's own colours. 25 is a quarter of the way round the colour wheel.
  To make a sprite look green or red, the effect has to be a number other than 0.

## Drawing with the pen

- The pen draws a line only while it is down and the sprite moves. `pen down` then a jump with
  `go to x: () y: ()` draws a straight line to the new place, which is usually not what a student wants:
  lift the pen, go, put it down.
- `erase all` erases everything drawn, not the sprites. A program that draws should start with it.
- The pen draws from the sprite's centre, and the sprite itself is still visible: hide it when the
  drawing is the point.
- `stamp` prints the sprite's picture where it stands; it needs no pen down.

## Values and variables

- A variable read before anything sets it is 0 or empty. Set it at the start of the script that uses it.
- `change [ v] by ()` needs the variable to hold a number; it does nothing useful on text.
- `ask [] and wait` stops the script until the student answers, then `(answer)` holds what
  they typed, until the next ask. Store it in a variable if it is needed later.
- A reporter goes in a slot as its block: `say (answer)`, `add (answer) to [list v]`, `say (score)`.
  Typed as text, `say [answer]` says the word "answer". The same holds for every variable and for
  `(x position)`, `(timer)` and `(mouse x)`.
- Counts are exact: four sides is `repeat (4)`, ten seconds counted down from 10 to 0 is eleven numbers.
  Check where a count starts and whether it stops before or after the last step.
- `(pick random () to ())` picks a whole number when both ends are whole numbers.
- Comparing with `<() = ()>` treats "5" and 5 as the same; comparing text ignores capitals.

## Several sprites

- A new sprite that is not from the library starts as a copy of the sprite that is open, with the
  same costumes. Anything the student must see as a shape (a grid, X and O marks, a bar, a board)
  is drawn with the pen, not made from sprites.
- Only the sprite's own scripts can move it. To make another sprite act, broadcast and let it listen.
- `broadcast [ v]` starts the receivers and carries on; `broadcast [ v] and wait` waits for them to
  finish. Use the waiting one when the next step depends on what they do.
- A clone runs the `when I start as a clone` script, not the flag script, and shares the sprite's
  variables unless the variable is for this sprite only.

# Program shapes

Hand-written, and every one of them compiles (test/patterns.test.js). Programs are made of a few
shapes; a model that is shown the right shape fills it in, instead of inventing a structure and
getting it wrong. `worker/core/patterns.js` puts the two or three that match a request in the prompt.

Each pattern is a heading, a `words:` line used to find it, a sentence saying what it is for and what
to change, and the blocks themselves in Scratch's words, indented by four spaces.

Add a pattern when a build fails because of its **structure**, not its blocks. Keep them short: the
model copies the shape and changes the numbers.

## Draw a grid with the pen

words: grid, board, squares, table, tic tac toe, noughts and crosses, maze, graph paper

A 3 by 3 grid of 100-step cells, drawn from the middle. Change the 3s for another size, the 100 for
another cell, and the start point to move it. The sprite is hidden because the drawing is the point.

    when green flag clicked
    hide
    erase all
    set pen size to (4)
    set [line v] to (0)
    repeat (4)
      pen up
      go to x: (-150) y: ((-150) + ((line) * (100)))
      pen down
      go to x: (150) y: ((-150) + ((line) * (100)))
      change [line v] by (1)
    end
    set [line v] to (0)
    repeat (4)
      pen up
      go to x: ((-150) + ((line) * (100))) y: (-150)
      pen down
      go to x: ((-150) + ((line) * (100))) y: (150)
      change [line v] by (1)
    end
    pen up

## Work out which cell was clicked

words: click, cell, square, grid, board, tic tac toe, choose, pick, tap

Turns a click into a cell number 1 to 9 on a 3 by 3 grid of 100-step cells centred on the stage, and
into the middle of that cell (`cellx`, `celly`) so something can be drawn there. Change the 100, the
150 and the 3 to match the grid.

    when green flag clicked
    forever
      wait until <mouse down?>
      set [col v] to ([floor v] of (((mouse x) + (150)) / (100)))
      set [row v] to ([floor v] of (((mouse y) + (150)) / (100)))
      if <<(col) < (3)> and <(row) < (3)>> then
        set [cell v] to ((((row) * (3)) + (col)) + (1))
        set [cellx v] to ((-100) + ((col) * (100)))
        set [celly v] to ((-100) + ((row) * (100)))
        broadcast [cell chosen v]
      end
      wait until <not <mouse down?>>
    end

## Keep a board in a list

words: board, cells, list, tic tac toe, empty, free, taken, win, three in a row

Nine cells in a list, empty at the start, each one set as it is taken. Reading a cell with
`(item (cell) of [board v])` is how a program checks whether it is free and who has won. Change 9 for another size.

    when I receive [new game v]
    delete all of [board v]
    set [n v] to (0)
    repeat (9)
      add [] to [board v]
      change [n v] by (1)
    end

    when I receive [cell chosen v]
    if <(item (cell) of [board v]) = []> then
      replace item (cell) of [board v] with (turn)
      broadcast [mark drawn v]
    end

## Follow the mouse

words: follow, mouse, cursor, pointer, chase, drag, paint

The sprite sits under the pointer for as long as the program runs. Swap `go to x: () y: ()` for
`glide (0.2) secs to x: () y: ()` to make it lag behind instead.

    when green flag clicked
    forever
      go to x: (mouse x) y: (mouse y)
    end

## Move with the arrow keys

words: arrow, keys, move, control, drive, steer, player

Each key is tested every loop, so two keys at once both work. Change 10 for speed.

    when green flag clicked
    forever
      if <key [right arrow v] pressed?> then
        change x by (10)
      end
      if <key [left arrow v] pressed?> then
        change x by (-10)
      end
      if <key [up arrow v] pressed?> then
        change y by (10)
      end
      if <key [down arrow v] pressed?> then
        change y by (-10)
      end
    end

## Keep score

words: score, points, count, lives, timer, collect

A variable set once at the start and changed when something happens. The score is shown by the
variable's own tick box on the stage, so nothing else is needed to display it.

    when green flag clicked
    set [score v] to (0)
    forever
      if <touching [Sprite1 v]?> then
        change [score v] by (1)
        wait (0.5) seconds
      end
    end

## Ask a question and check the answer

words: ask, question, answer, quiz, maths, spelling, type, input, check

Asks, keeps the reply, compares it, and says whether it was right. `(answer)` only holds the
last reply, so it is copied into a variable before anything else is asked.

    when green flag clicked
    set [a v] to (pick random (1) to (10))
    set [b v] to (pick random (1) to (10))
    ask (join (join (a) [ + ]) (b)) and wait
    set [reply v] to (answer)
    if <(reply) = ((a) + (b))> then
      say [Correct!] for (2) seconds
    else
      say [Not quite.] for (2) seconds
    end

## Give the student a time limit

words: timer, seconds, time limit, countdown, before time runs out, race

One script counts down while another does the work; whichever finishes first stops the rest.
Change 6 for another limit.

    when I receive [round starts v]
    set [time left v] to (6)
    repeat until <(time left) = (0)>
      wait (1) seconds
      change [time left v] by (-1)
    end
    if <(answered) = (0)> then
      broadcast [out of time v]
    end

## Bounce around the stage

words: bounce, ball, move around, edge, pong, screensaver

Moves for ever and turns at the walls. `if on edge, bounce` handles every edge, so no position
checks are needed.

    when green flag clicked
    go to x: (0) y: (0)
    point in direction (45)
    forever
      move (10) steps
      if on edge, bounce
    end

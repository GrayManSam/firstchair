# Sheet

- `set(cell, raw)`: a string starting with `=` is a formula. Any other str, int, float or bool is stored
  as it is. None clears the cell. Cell names such as `B12` are case-insensitive.
- `get(cell)`: the current value. An empty cell is None. Errors are `CellError` values.
- `formula(cell)`: the raw content, with formula references kept up to date by row changes.
- Dependency chains of 5,000 cells must work.

## Formulas
Operators from loosest to tightest, all binary ones left-associative: comparisons (`= <> < <= > >=`), `&`,
`+ -`, `* /`, `^`, unary `+ -`, postfix `%` (divides by 100). So `=-2^2` is 4 and `=2^-1` is 0.5.
Literals: numbers, `TRUE`, `FALSE`, `"text"` (with `""` for a quote) and `#REF!`. References: `A1`, `$A$1`,
`a1`. Ranges such as `A1:B3` appear only as function arguments, with corners in any order. Whitespace
between tokens is ignored. Function names are case-insensitive.

- Arithmetic: TRUE is 1, FALSE is 0, an empty cell is 0. Text is `#VALUE!`, even text like "5".
  Division by zero is `#DIV/0!`.
- `&`: an empty cell is "", booleans are TRUE and FALSE, whole-number floats print without `.0`.
- Comparisons: any number < any text < any boolean. Text compares case-insensitively. An empty cell acts
  as 0, "" or FALSE to match the other side.
- A formula that is only a reference to an empty cell gives 0.
- If both operands are errors, the left one is the result.

## Functions
- `SUM`, `COUNT`, `MAX`, `AVERAGE`: any number of arguments. A range, or a single reference, counts only its
  numbers: text, booleans and empty cells are skipped. Other arguments convert as in arithmetic. Errors
  are the result, except that COUNT skips them. With no numbers, SUM and MAX give 0 and AVERAGE gives `#DIV/0!`.
- `IF(test, a, b)`: evaluates only the chosen branch. Without `b`, a false test gives FALSE. A number is true
  when it is not 0. Text is `#VALUE!`.
- `IFERROR(value, fallback)`.

## Errors
Unparseable formula `#PARSE!`. Unknown function `#NAME?`. Every cell on a reference cycle is `#CYCLE!`, even
if it uses IFERROR. Cells outside the cycle see it as an ordinary error. Cells recover when the cycle is broken.
Branches an IF did not choose do not count toward a cycle.

## Rows
- `insert_row(n)` puts an empty row before row n. `delete_row(n)` removes row n. Cells below move.
- References in every formula follow the cells they pointed to, `$` included. A reference to the deleted row
  becomes `#REF!`.
- A range grows when a row is inserted inside it and shrinks when one of its rows is deleted. A range with
  no rows left becomes `#REF!`.
- The rest of the formula text stays exactly as written, text literals and function names included.

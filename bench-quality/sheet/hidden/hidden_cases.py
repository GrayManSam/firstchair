from errors import CellError as E
from sheet import Sheet
def S(**cells):
    s = Sheet()
    for k, v in cells.items(): s.set(k, v)
    return s
def ev(f, want, **cells):
    s = S(**cells); s.set("Z99", f); got = s.get("Z99")
    assert got == want and (type(got) is bool) == (type(want) is bool), (f, got, want)
def case_precedence(): ev("=1+2*3-4/2", 5); ev("=10-3-2", 5); ev("=(1+2)*3", 9)
def case_unary_power(): ev("=-2^2", 4); ev("=2^-1", 0.5); ev("=2^3^2", 64); ev("=--3", 3)
def case_percent(): ev("=50%*4", 2); ev("=-50%", -0.5); ev("=200%%", 0.02)
def case_concat(): ev('="a""b"&1+1', 'a"b2'); ev("=A1&TRUE&4/2", "TRUE2")
def case_compare_chain(): ev("=1&2=\"12\"", True); ev("=3>2>1", True)
def case_compare_types(): ev('=99<"a"', True); ev('="zzz"<FALSE', True); ev('="ABC"="abc"', True); ev('=1=TRUE', False)
def case_compare_empty(): ev('=A1=""', True); ev("=A1=0", True); ev("=A1=FALSE", True)
def case_empty(): ev("=A1", 0); ev("=A1+1", 1); assert S().get("A1") is None
def case_text_arith(): ev("=A1+1", E("#VALUE!"), A1="5"); ev("=TRUE+1", 2)
def case_div_zero(): ev("=1/A1", E("#DIV/0!"))
def case_left_error(): ev('=("x"+1)+1/0', E("#VALUE!")); ev('=1/0&("x"*1)', E("#DIV/0!"))
def case_aggregate_ranges(): ev("=SUM(B2:A1)", 5, A1=2, B1="7", A2=True, B2=3); ev("=COUNT(A1:A4)", 2, A1=1, A2="x", A3=2.5)
def case_aggregate_scalars(): ev("=SUM(TRUE,2)", 3); ev("=SUM(A1,2)", 2, A1=True); ev('=SUM("3")', E("#VALUE!"))
def case_aggregate_none(): ev("=MAX(A1:A3)", 0); ev("=AVERAGE(A1:A3)", E("#DIV/0!")); ev("=MAX(A1:A2)", -3, A1=-5, A2=-3)
def case_aggregate_errors(): ev("=SUM(A1:A2)", E("#DIV/0!"), A1="=1/0", A2=1); ev("=COUNT(A1:A2,1/0)", 1, A1="=1/0", A2=1)
def case_if(): ev("=IF(0,1/0,7)", 7); ev("=if(1>2,1)", False); ev('=IF("a",1,2)', E("#VALUE!")); ev("=IF(1/0,1,2)", E("#DIV/0!"))
def case_iferror(): ev("=IFERROR(1/0,9)", 9); ev("=IFERROR(3,1/0)", 3)
def case_name(): ev("=NOPE(1)", E("#NAME?")); ev("=LOG10(1)", E("#NAME?"))
def case_parse():
    for f in ("=", "=1+", "=(1", "=1 2", '="a', "=A1:A2", "=SUM(1,,2)", "=)"): ev(f, E("#PARSE!"))
def case_case_and_space(): ev("= sum( a1 , $A$1 ) ", 4, A1=2)
def case_recalc():
    s = S(A1=1, B1="=A1+1", C1="=B1*2"); assert s.get("C1") == 4
    s.set("a1", 5); assert s.get("c1") == 12; s.set("A1", None); assert s.get("C1") == 2
def case_cycle():
    s = S(A1="=IFERROR(B1,1)", B1="=A1", C1="=B1+1", D1="=IFERROR(A1,5)")
    assert [s.get(c) for c in ("D1", "C1", "B1", "A1")] == [5, E("#CYCLE!"), E("#CYCLE!"), E("#CYCLE!")]
    s.set("B1", 3); assert s.get("C1") == 4 and s.get("A1") == 3
def case_self_range_cycle(): s = S(A1=1, A2="=SUM(A1:A2)"); assert s.get("A2") == E("#CYCLE!")
def case_lazy_cycle(): s = S(A1="=IF(TRUE,1,B1)", B1="=A1+1"); assert s.get("B1") == 2 and s.get("A1") == 1
def case_deep_chain():
    s = S(A1=1)
    for i in range(2, 5001): s.set(f"A{i}", f"=A{i-1}+1")
    assert s.get("A5000") == 5000
def case_insert():
    s = S(A1=1, A2=2, A3="=A1+$A$2", B1="=SUM(A1:A2)"); s.insert_row(2)
    assert s.formula("A4") == "=A1+$A$3" and s.get("A4") == 3 and s.get("A2") is None
    assert s.formula("B1") == "=SUM(A1:A3)"; s.set("A2", 10); assert s.get("B1") == 13
def case_insert_text_kept():
    s = S(A1='= "A5" & a5 + LOG10( A5 )'); s.insert_row(2); assert s.formula("A1") == '= "A5" & a6 + LOG10( A6 )', s.formula("A1")
def case_insert_above_range(): s = S(B9="=SUM(A2:A3)"); s.insert_row(2); assert s.formula("B10") == "=SUM(A3:A4)"
def case_delete():
    s = S(A1=1, A2=2, A3=3, B1="=A2+1", C1="=A3"); s.delete_row(2)
    assert s.formula("B1") == "=#REF!+1" and s.get("B1") == E("#REF!") and s.formula("C1") == "=A2" and s.get("C1") == 3
def case_delete_range():
    s = S(D1="=SUM(A2:A4)", E1="=SUM(A3:A3)", F1="=SUM(A3:A5)", G1="=SUM(A1:A3)"); s.delete_row(3)
    assert [s.formula(c) for c in ("D1", "E1", "F1", "G1")] == ["=SUM(A2:A3)", "=SUM(#REF!)", "=SUM(A3:A4)", "=SUM(A1:A2)"]
    assert s.get("E1") == E("#REF!")
def case_delete_reversed_range():
    s = S(D1="=SUM(A4:A2)"); s.delete_row(4); s.set("A2", 1); s.set("A3", 2); s.set("A4", 50); assert s.get("D1") == 3, s.formula("D1")

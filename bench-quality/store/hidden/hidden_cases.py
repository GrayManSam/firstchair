from store import Store, TransactionError
class Clock:
    t = 100
    def __call__(self): return self.t
def mk(): c = Clock(); return Store(c), c
def raises(kind, fn, *a, **k):
    try: fn(*a, **k)
    except kind: return
    raise AssertionError(f"no {kind.__name__}")
def case_expiry_moment():
    s, c = mk(); s.set("a", 1, ttl=5); c.t = 104.9; assert s.get("a") == 1; c.t = 105; assert s.get("a") is None and s.keys() == []
def case_ttl_cleared(): s, c = mk(); s.set("a", 1, ttl=5); s.set("a", 2); c.t = 900; assert s.get("a") == 2
def case_ttl_zero(): s, c = mk(); s.set("a", 1); raises(ValueError, s.set, "a", 2, ttl=0); raises(ValueError, s.set, "a", 2, ttl=-1); assert s.get("a") == 1
def case_falsy():
    s, c = mk()
    for v in (0, "", [], False): s.set("a", v); assert s.get("a", "d") == v
def case_stored_none(): s, c = mk(); s.set("a", None); assert s.get("a", "d") is None and s.keys() == ["a"] and s.delete("a") is True
def case_isolated_in(): s, c = mk(); v = {"x": [1]}; s.set("a", v); v["x"].append(2); assert s.get("a") == {"x": [1]}
def case_isolated_out(): s, c = mk(); s.set("a", {"x": [1]}); s.get("a")["x"].append(2); assert s.get("a") == {"x": [1]}
def case_delete_expired(): s, c = mk(); s.set("a", 1, ttl=1); c.t = 200; assert s.delete("a") is False and s.delete("zz") is False
def case_keys_deleted_in_txn(): s, c = mk(); s.set("a", 1); s.set("b", 1); s.begin(); s.delete("a"); assert s.keys() == ["b"]; s.rollback(); assert s.keys() == ["a", "b"]
def case_nested_delete_commit():
    s, c = mk(); s.set("a", 1); s.begin(); s.begin(); s.delete("a"); s.commit(); assert s.get("a") is None; s.commit(); assert s.get("a") is None and s.keys() == []
def case_nested_rollback(): s, c = mk(); s.begin(); s.set("a", 1); s.begin(); s.set("a", 2); s.rollback(); assert s.get("a") == 1; s.commit(); assert s.get("a") == 1
def case_no_txn():
    s, c = mk(); s.set("a", 1); raises(TransactionError, s.commit); raises(TransactionError, s.rollback); assert s.get("a") == 1
def case_expired_in_txn_hides_outer(): s, c = mk(); s.set("a", 1); s.begin(); s.set("a", 2, ttl=1); c.t = 200; assert s.get("a") is None; s.commit(); assert s.get("a") is None
def case_incr_keeps_ttl(): s, c = mk(); s.set("a", 1, ttl=10); c.t = 105; assert s.incr("a", 2) == 3; c.t = 109; assert s.get("a") == 3; c.t = 110; assert s.get("a") is None
def case_incr_expired(): s, c = mk(); s.set("a", 7, ttl=1); c.t = 200; assert s.incr("a") == 1; c.t = 9999; assert s.get("a") == 1
def case_incr_types():
    s, c = mk()
    for v in (True, False, "", None, 1.5, []): s.set("a", v); raises(TypeError, s.incr, "a"); assert s.get("a", "d") == v
def case_incr_rollback(): s, c = mk(); s.set("a", 1, ttl=10); s.begin(); s.incr("a"); s.rollback(); assert s.get("a") == 1
def case_index_existing(): s, c = mk(); s.set("a", "x"); s.add_index("v", lambda v: v); assert s.find("v", "x") == ["a"]
def case_index_update(): s, c = mk(); s.add_index("v", lambda v: v); s.set("a", "x"); s.set("a", "y"); assert s.find("v", "x") == [] and s.find("v", "y") == ["a"]
def case_index_rollback(): s, c = mk(); s.add_index("v", lambda v: v); s.set("a", "x"); s.begin(); s.set("a", "y"); s.set("b", "x"); assert s.find("v", "x") == ["b"]; s.rollback(); assert s.find("v", "x") == ["a"] and s.find("v", "y") == []
def case_index_made_in_txn(): s, c = mk(); s.set("a", 1); s.begin(); s.add_index("v", lambda v: v); s.rollback(); assert s.find("v", 1) == ["a"]
def case_index_expiry(): s, c = mk(); s.add_index("v", lambda v: v); s.set("a", "x", ttl=1); c.t = 101; assert s.find("v", "x") == []
def case_index_unhashable(): s, c = mk(); s.add_index("v", lambda v: v); s.set("a", [1]); s.set("b", [2]); assert s.find("v", [1]) == ["a"]
def case_index_none(): s, c = mk(); s.add_index("v", lambda v: None); s.set("a", 1); assert s.find("v", None) == []; raises(KeyError, s.find, "nope", 1)
def case_index_fn_cannot_mutate():
    s, c = mk(); s.set("a", [2, 1]); s.add_index("v", lambda v: (v.sort(), v[0])[1]); s.find("v", 1); assert s.get("a") == [2, 1]
def case_snapshot_time(): s, c = mk(); s.set("a", 1, ttl=5); p = s.snapshot(); c.t = 900; assert p.get("a") == 1 and p.keys() == ["a"]
def case_snapshot_writes(): s, c = mk(); s.begin(); s.set("a", 1); p = s.snapshot(); s.rollback(); s.set("a", 5); s.incr("a"); assert p.get("a") == 1 and p.get("b", 3) == 3
def case_snapshot_incr(): s, c = mk(); s.set("a", 1); p = s.snapshot(); s.incr("a"); assert p.get("a") == 1
def case_snapshot_mutation(): s, c = mk(); s.set("a", [0]); p = s.snapshot(); p.get("a").append(1); assert p.get("a") == [0] and s.get("a") == [0]
def case_snapshot_expired_before(): s, c = mk(); s.set("a", 1, ttl=1); c.t = 101; p = s.snapshot(); c.t = 100; assert p.get("a") is None and p.keys() == []

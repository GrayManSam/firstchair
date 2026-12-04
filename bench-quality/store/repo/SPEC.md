# Store(clock)

`clock()` returns the current time in seconds. A key is live until its time to live runs out.

- `set(key, value, ttl=None)`: the key expires once `ttl` seconds have passed, at exactly that moment. Without
  a ttl it never expires, even if it had one before. A ttl of 0 or less raises ValueError and changes nothing.
- `get(key, default=None)`: the live value. Callers can never change stored data through a value they passed in or got back.
- `delete(key)`: returns whether a live key was removed.
- `keys(prefix="")`: live keys, sorted.
- `incr(key, by=1)`: adds to an int and returns the result. A missing or expired key starts at 0 with no ttl. A live key keeps
  its expiry time. A value that is not an int, or is a bool, raises TypeError.
- `begin()`, `commit()`, `rollback()`: transactions nest. Reads see the changes of all open transactions. A commit
  merges into the enclosing transaction. Without an open transaction, commit and rollback raise TransactionError.
- `add_index(name, fn)`: indexes current and future values. `find(name, value)` returns the sorted live keys whose
  `fn(stored value)` equals `value`, and always agrees with `get`, also inside and after transactions. `fn` may return unhashable
  values and cannot change stored data. None means not indexed, so finding None returns []. An index outlives a rollback. An unknown name raises KeyError.
- `snapshot()`: a read-only view with `get` and `keys`, frozen at the moment it was taken. Later writes, commits,
  rollbacks and the passing of time do not change it. Callers cannot change it through values it returns.

"""One file per app, and nothing else.

Each module here declares what its app may ask for: which scopes, which routes, how hard it may
push. The rules are data, and one evaluator in `policy.py` reads them - so a change to one app's
file cannot change another app's behaviour, and no app file contains logic that could go wrong on
its own.
"""

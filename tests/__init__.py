
# Tests never check the real internet: the "is the connection up?" probe always says yes (tests of the dropout
# handling pass their own check).
from defecttool import parallel as _parallel

_parallel.online = lambda max_age=10.0: True

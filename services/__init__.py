"""Equipment Lending microservices.

Two independently deployable Flask services:

* ``services.items`` owns equipment records (PostgreSQL ``items`` database).
* ``services.loans`` owns loans and the double-booking invariant
  (PostgreSQL ``loans`` database).

They never share a database. The only coupling is a small set of internal
HTTP calls, protected by a shared token and blocked at the nginx edge.
"""

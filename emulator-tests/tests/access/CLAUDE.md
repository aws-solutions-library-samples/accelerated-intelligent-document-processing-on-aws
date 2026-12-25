# access

Tests here assert who can get into the application, and what the REST API answers them.

**Belongs here:** the first login, sessions, user groups, a call the API refuses.

**Goes elsewhere:** which group may call which operation. `make api-test-static` checks
every operation against `scripts/api_rbac_expectations.yaml`, so do not repeat that table
here. What a signed-in user does on the screen is `web_ui`.

The emulator sends no email, so `harness/users.py` sets the temporary password through the
Cognito admin API. The user is then in the state the invitation leaves.

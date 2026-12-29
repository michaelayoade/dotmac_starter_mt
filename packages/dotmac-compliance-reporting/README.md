# dotmac-compliance-reporting

This package owns a tenant's duties (returns, payments, reconciliations): when
each is due, its periods, and the files looked at and sent for them. An earlier
evidence-pack and filing layer was removed: nothing reached it.

Source domains retain their facts, Files retains bytes, rendering retains
documents, Durable Timers schedules and Integrator transports.

## Calendar

Each duty (an obligation) has a rhythm, a responsible person, and rules from a
day on (due day, months after the period, a percentage). Periods are made three
months ahead and stay on the page until somebody gives the proof or says why the
duty does not apply. Nothing is filed or paid by the app. No rule is preset.

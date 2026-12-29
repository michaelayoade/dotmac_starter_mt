# dotmac-connector-currency-api

Daily exchange rates (`fx.rates.daily.v1`) from the free community data set
`fawazahmed0/currency-api`, the source in use today. No account and no key. Only
a currency code leaves the application. It is off until a person connects it on
the connections page and chooses it under "Provides".

It is a community data set, not a central bank or a paid feed, with no promise
of availability or correctness. Whether it may be used for the books is for the
company's accountant to say.

`GET {host}/v1/currencies/{code}.json` gives `{"date": "YYYY-MM-DD", "<code>":
{"<other>": units of other for one of code}}`. The second host is the fallback
the data set names.

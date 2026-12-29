# dotmac-connector-webchat

The chat window on a company's website (`messaging.visitor.v1`). On the
connections page: the websites that may show it, one address per line, such as
`https://www.example.com`. None entered means none may.

It calls nothing outside: visitors' browsers come to the integrator's visitor
door. The widget is one tag on the website:

    <script src="https://APP/api/integrations/visitors/CONNECTION-ID/widget.js" defer></script>

It is answered only while "Website visitors may write in" is on, the connection
is on and the website is on its list. A website with its own content security
policy must allow the application's address for scripts and connections.

One header of the application stops the script: with
`Cross-Origin-Resource-Policy: same-origin` (or `same-site`, for a website on
another domain) the browser does not load `widget.js` on the website. The
application does not send it unless its security policy sets it.

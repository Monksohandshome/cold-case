Flask app with SERVER_NAME="example.test" misroutes requests depending on
subdomain_matching / host_matching flags. Expected behavior (new parametrized
test `test_server_name_matching`, currently FAILING at this snapshot):

- subdomain_matching=False, host_matching=False: requests to example.test,
  abc.example.test and xyz.other.test all hit the default route ("default").
  SERVER_NAME must not restrict requests to only that domain.
- subdomain_matching=True, host_matching=False: example.test -> "default",
  abc.example.test -> "abc", xyz.other.test -> "<invalid>".
- subdomain_matching=False, host_matching=True: example.test -> "default",
  abc.example.test -> "abc", xyz.other.test -> "default".

Routes under test:
  @app.route("/", defaults={"name": "default"}, host="<name>")
  @app.route("/", subdomain="<name>", host="<name>.example.test")

Find which historical commit(s) created this behavior, explain the causal
chain, and patch the library (not the tests) so the test passes.

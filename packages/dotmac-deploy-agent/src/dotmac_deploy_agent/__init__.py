"""The agent on a server: fetch signed orders, check them, run the deploy engine,
report. It decides nothing and holds no control-plane or database credential."""

__version__ = "0.1.0a1"
#: Rises with every released agent. The image carries it as the label
#: `io.dotmac.agent.build`; a server never takes a lower one from an order.
BUILD = 1

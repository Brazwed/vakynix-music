"""Mother-side music system code.

Submodules:
    - dispatcher:        command dispatching to child bots
    - heartbeat_poller:   background health checker for children
    - rate_limit:         sliding-window rate limiter for music commands
    - youtube:            YouTube resolver for track URLs
"""

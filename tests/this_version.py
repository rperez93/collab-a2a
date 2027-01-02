"""What a client of this very version says of itself, for a test that writes a request by hand (not a test).

Written out – «2», «2.0.0» – it was right for as long as the major was: 105 test files said so,
and on the day the version became 3.0.0 each of them was a peer of another major, refused.
"""

from collab.compatibility import MINIMUM_VERSION, PROTOCOL_HEADER, PROTOCOL_MAJOR, VERSION_HEADER

#: Beside `Authorization`, on a request of a member's.
OUR_HEADERS = {PROTOCOL_HEADER: str(PROTOCOL_MAJOR), VERSION_HEADER: MINIMUM_VERSION}

#: In the body of a join.
OUR_JOIN = {"protocol_major": PROTOCOL_MAJOR, "version": MINIMUM_VERSION}

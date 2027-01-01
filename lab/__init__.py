"""The shared research engine: one recorded search per job, reached by every client through ``lab.service``."""
from kit import runtime

runtime.child()  # A program that Jarvis started for a calculation ends here if its code is not the one of that Jarvis.

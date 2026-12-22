# A cache whose keys are removed after a time that is set for each of them.
# This happens on add() or fetch() calls.
#
import json
import os
import time
from bisect import insort


class AutoflushCache:
    def __init__(self, null_return=None, limit=500):
        self.cache = {}         # key -> val pairs
        self.clear_time = []    # sorted (abs_timeout, key) tuples
        self.null_return = null_return
        self.limit = limit      # Maximum number of keys
        self.modified = False   # Not saved yet

# Remove any out-of-date items.
# These can be found at the head of the clear_time array.
#
    def flush(self):
        now = time.time()
        while self.clear_time and self.clear_time[0][0] <= now:
            self.cache.pop(self.clear_time.pop(0)[1], None)

# Add a key/val pair with its absolute timeout.
# It is allowed to overwrite an existing key.
#
    def add(self, key, val, abs_timeout):
        self.flush()
        if key in self.cache:
            self.clear_time = [item for item in self.clear_time if item[1] != key]
        self.cache[key] = val
        insort(self.clear_time, (int(abs_timeout), key))
        self.modified = True
# Too many keys: remove those that would stay the longest, as the ones that
# end first are the current ones.
        while len(self.clear_time) > self.limit:
            self.cache.pop(self.clear_time.pop()[1], None)

# Get the value for a key, or the null_return if there is no such key.
#
    def fetch(self, key):
        self.flush()
        return self.cache.get(key, self.null_return)

# Remove all keys
#
    def purge(self):
        self.cache = {}
        self.clear_time = []
        self.modified = True

# Write all keys to a file, if something has changed since the last time.
# The values must be lists or tuples of simple types.
#
    def save(self, filename):
        if not self.modified:
            return
        self.flush()
        try:
            if self.clear_time:
                data = [(until, key, self.cache[key]) for (until, key) in self.clear_time]
                with open(filename + ".tmp", "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
                os.replace(filename + ".tmp", filename)
            elif os.path.exists(filename):
                os.remove(filename)
            self.modified = False
        except OSError as e:
            print("[AutoflushCache] save: %s" % e)

# Read the keys from a file, those that are out of date are dropped.
# A missing or damaged file is an empty cache.
#
    def load(self, filename):
        try:
            with open(filename, encoding="utf-8") as f:
                data = sorted((int(until), str(key), tuple(val)) for (until, key, val) in json.load(f))
        except FileNotFoundError:
            return
        except (OSError, ValueError, TypeError) as e:
            print("[AutoflushCache] load: %s" % e)
            return
        self.cache = {key: val for (until, key, val) in data}
        self.clear_time = [(until, key) for (until, key, val) in data]
        self.modified = False
        self.flush()

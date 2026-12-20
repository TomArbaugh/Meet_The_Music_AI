"""Questions with the textbook page that should answer them (or None: nothing should be returned)."""

# (question, a page title that must be among the results)
LOOSE_AND_PLAIN = [
    ("that chord borrowed from the parallel minor", "Modal Mixture"),
    ("a chord that briefly makes the next chord feel like home", "Tonicization"),
    ("why does the melody feel like it wants to go up", "Tendency"),
    ("how songs jump up a step near the end", "Modulation"),
    ("the I IV V pattern in blues", "blues"),
    ("a note held over that clashes then settles", "Embellishing"),
    ("how to tell the key from the sharps and flats", "Key signatures"),
    ("ending a minor piece on a major chord", "Modal Mixture"),
    ("a chord that sounds unfinished at the end of a phrase", "cadence"),
    ("how do I count beats in 6/8", "Meter"),
    ("what is a secondary dominant", "Tonicization"),
    ("what's a borrowed chord", "Modal Mixture"),
]
# Written after the first twelve, before any tuning against them.
FRESH = [
    ("what does it mean when a song suddenly changes key", "Modulation"),
    ("why does the dominant want to go to the tonic", "Tendency"),
    ("how are triads built from a scale", "Triads"),
    ("what is the difference between major and minor", "Triads"),
    ("what's a deceptive cadence", "cadence"),
    ("how do I read roman numerals", "Roman numerals"),
    ("how do you write a chord progression in a minor key", "minor"),
    ("what is syncopation", "Syncopation"),
    ("how do the notes in a chord stack up", "Triads"),
    ("what is a passing tone", "Embellishing"),
]
NOTHING = [
    "play bars 2-3", "hi", "what's the weather", "how do I practice this",
    "what key is this in", "tell me a joke", "who won the world cup", "can you play measure 4", "what chord is in bar 3",
    "write a python script", "thanks!", "is there a borrowed chord in measure 7", "how fast should I play this",
    "what's the best guitar brand", "explain quantum physics",
]

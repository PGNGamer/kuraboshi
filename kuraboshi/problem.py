"""Something a person should read, not a fault in the program."""


class Problem(Exception):
    """Something the person can be told about. code is the web status."""

    def __init__(self, text, code=400):
        super().__init__(text)
        self.text, self.code = text, code

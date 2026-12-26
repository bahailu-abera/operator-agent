class RoutingError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


class Retryable(RoutingError):
    pass


class BudgetExceeded(RoutingError):
    pass


class Refusal(RoutingError):
    pass


class ContextExceeded(RoutingError):
    pass


class InvalidOutput(RoutingError):
    pass

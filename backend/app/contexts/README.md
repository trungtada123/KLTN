# Backend contexts

Every context has `domain/`, `application/` and `infrastructure/`. Add a file to the smallest context that owns the rule. Do not create a generic `utils` folder for domain behavior; put shared primitives in `shared/` only when at least two contexts use the same stable concept.

# Incident $incident_id

Detected at $t_detect (trigger: $trigger). $window_line

## SLO state before any action (measured at $slo_t)

$slo_state

## Candidates

$candidates

## Investigation scope

The tools accept only these services: $scope.

## Dependency neighbours of the candidates (1 hop)

$neighbours

## Actions so far

$actions_done of at most $n_max actions have been taken in this incident.

Investigate with the tools until one candidate is confirmed by at least $min_evidence evidence families including metrics, or until you conclude that none can be. Then reply without a tool call; you will be asked for the decision.

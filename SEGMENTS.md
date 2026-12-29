# Bounded discharge without threshold chatter

Power is a rate (kW); exported energy is its integral over time (kWh). Ten kW at the meter for one hour is 10 kWh, but ten kW for 7.2 minutes is 1.2 kWh. Native battery discharge also supplies household load; net meter export is lower and varies with load and solar. The controller does not enforce a lower inverter power setpoint that the native service cannot support.

In 1.6.2 a new segment must fit **in full** above the household reserve, reaction allowance and existing start SOC hysteresis. The duration is bounded by the configured maximum command time, deadline and remaining export target. Insufficient surplus waits rather than repeatedly starting a one-minute remainder. No new routine settings are required.

Once a segment is owned, the arbiter and independent watchdog use running-safety checks. They do not require enough headroom for a second segment. The start SOC deadband is used for starting, while the reaction allowance and household reserve remain protected during running. The controller still stops for reserve/reaction-buffer crossing, disable, stale data, faults, overrides, weather outside the learned range, competing legacy automation, mode/event changes, cancellation, budget exhaustion or deadline. Ownership, subsequent physical confirmation, bounded inverter timers and the configured cooldown remain in place.

Forecast changes can legitimately stop a segment early. The change suppresses artificial threshold chatter; it does not promise every command will run its full duration or relax hard stops. Commands are not kept running to satisfy a minimum runtime when doing so would violate safety.

Replay estimates assume household load would be unchanged, native commands and stop requests succeed, and physical state confirmation arrives. They are not records of discharge and cannot certify command latency or physical inverter behaviour. No live inverter test is performed by offline tests.

An initial idle report can predate execution of a successful command. While waiting for fresh fast-discharge status, battery output and metered grid export, keep ownership and enforce the normal running safety gates, watchdog and deadline. Require physical evidence within the confirmation interval. On timeout latch the fault and follow the owned stop path. Only a confirmed session can end normally on idle with zero time remaining.

If a start is still unconfirmed, the periodic loop can request a refresh of the configured grid sensor at approximately 30 and 65 seconds. This refreshes the shared inverter coordinator without changing global polling, sending another command or holding the dispatch lock. Each request has a 12-second wait limit. The elapsed confirmation deadline continues to apply. A cloud service that returns stale readings can still trigger a protective stop and latch. Never use a refresh as proof of physical discharge.

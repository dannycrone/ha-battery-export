# Protect tonight timing (1.6.3)

When activated, Protect tonight expires at the next configured cheap import start. With 23:30–05:30 cheap charging, activation at 08:00 or during the early-morning cheap window protects the coming evening until 23:30. Activation at or after 23:30 protects until the following evening's 23:30. With a 00:00 start, daytime activation expires at midnight on the next date.

The deadline uses HA's local timezone and the same DST wall-time resolver as cheap charging. It is stored as an absolute timestamp and survives restart; an expired deadline is not moved to the following night. Missed expiry is handled by the normal controller tick. While protection is still active, changing cheap-window settings recalculates its next-start deadline. A temporarily invalid equal-start/end window retains an existing deadline and refuses new activation rather than partly enabling the switch.

Protection levels are unchanged: extra caution uses the existing 99th percentile and historical safety floor, plus any separately configured Protect tonight floor. It does not enable export, initiate charging or lower the inverter's minimum SOC.

The separate temporary reserve override continues to use `override_hours`, labelled **Temporary reserve override duration**. Changing that duration does not shorten or extend Protect tonight. Turning Protect tonight off clears its deadline.

Recovery: restore the preceding component source and restart HA while export is disabled. Existing learned history and energy archives are unaffected. Since v1.6.4 the saved Export switch is preserved across restarts, with a separate startup safety gate. New installations remain off by default.

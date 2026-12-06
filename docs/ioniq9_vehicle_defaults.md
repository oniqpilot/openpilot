# Ioniq 9 vehicle defaults

Choosing the Ioniq 9 saves the car together with `CanfdHDA2=1` (HDA II)
and `SpeedFromPCM=0` (openpilot longitudinal control with curve and camera
deceleration). In the web picker and intro this happens as soon as the car
is selected. A reload during first setup reopens the wizard until setup is
completed. Hioniq phone setup saves the car and connection in one request.

The connection step sets `HyundaiCameraSCC` and `EnableRadarTracks`. The
current ADAS preset reasserts the two vehicle defaults. If a camera harness
requires a different HDA generation or longitudinal policy, its connection
preset can override either baseline value.

Existing settings are retained on boot and update. Connection check reports
stored values that differ from the vehicle defaults as read-only guidance.
With the vehicle parked, reselect the Ioniq 9 from Tools → Vehicle Selection
to reapply them. Select ADAS in the connection step to restore its SCC and
radar track values as well. Connection check uses the saved connection method
to decide whether to show ADAS-specific warnings. The method travels with
settings backups. Existing installations with no saved method retain their
legacy ADAS guidance. Restoring a backup that omits the method saves an explicit
unknown state until the owner applies a connection preset. Applying a settings
profile or Reset Defaults preserves the saved method when their inputs omit it.

Backup export snapshots the connection values together. Selectively restoring a
connection setting also restores its saved method when compatible. If a
method change requires other differing connection settings from the backup,
select them together. A failed connection write rolls back the group.

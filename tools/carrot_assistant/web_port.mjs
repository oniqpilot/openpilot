// Copy of openpilot/selfdrive/carrot/web_port.env (this container does not ship the repo);
// test_web_port.py pins both numbers to that file.
export const WEB_PORT = 4561;
// The old web port: only where an already-paired phone came from. remove after 2027.03 (≈ two Release builds after 4561 ships)
export const LEGACY_WEB_PORT = 7000;

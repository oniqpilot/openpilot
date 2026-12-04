package me.shind0.carrotweb;

/** Copy of openpilot/selfdrive/carrot/web_port.env; test_web_port.py pins both numbers to that file. */
public final class WebPort {
  public static final int PORT = 4561;
  /** The old web port: only where an already-paired phone came from. remove after 2027.03 (≈ two Release builds after 4561 ships) */
  public static final int LEGACY_PORT = 7000;
  private WebPort() {}
}

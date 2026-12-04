package me.shind0.carrotweb;

import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.function.Consumer;

/** Host JVM coverage for the callback that openDevice uses to start recovery. */
public final class MainActivityRecoveryTest {
  private static void check(String savedAddress, List<String> expectedOrigins) {
    int[] calls = {0};
    Consumer<String> onDone = message -> {};
    MainActivity.startDeviceRecovery("192.168.0.178", savedAddress, (target, previous, completion) -> {
      calls[0]++;
      if (!"http://192.168.0.178:4561".equals(target)) {
        throw new AssertionError("Unexpected recovery destination: " + target);
      }
      if (!expectedOrigins.equals(previous)) {
        throw new AssertionError("Expected " + expectedOrigins + ", got " + previous);
      }
      if (completion != onDone) {
        throw new AssertionError("Recovery must receive the original completion callback");
      }
    }, onDone);
    if (calls[0] != 1) {
      throw new AssertionError("Recovery must start exactly once");
    }
  }

  public static void main(String[] args) {
    check("192.168.0.178", Arrays.asList("http://192.168.0.178:4561", "http://192.168.0.178:" + WebPort.LEGACY_PORT));
    check("", Collections.emptyList());
    check("8.8.8.8", Collections.emptyList());
    System.out.println("MainActivity recovery checks passed: 3");
  }
}

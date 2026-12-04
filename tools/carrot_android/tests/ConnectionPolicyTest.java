import me.shind0.carrotweb.ConnectionPolicy;
import me.shind0.carrotweb.WebPort;

public class ConnectionPolicyTest {
  private static int checks;
  private static void check(boolean value) { checks++; if (!value) throw new AssertionError("Connection check " + checks); }
  public static void main(String[] args) throws Exception {
    String token=ConnectionPolicy.nonce(), nonce=ConnectionPolicy.nonce();
    String old="http://10.225.84.19:4561", next="http://192.168.0.178:4561";
    check(ConnectionPolicy.token(token)); check(!token.equals(nonce));
    check(ConnectionPolicy.origin(old)); check(ConnectionPolicy.origin(next));
    for (String bad : new String[]{"http://8.8.8.8:4561","http://192.168.0.178:4561/","http://user@192.168.0.178:4561","https://192.168.0.178:4561","http://192.168.0.178:7001","http://192.168.0.178.evil:4561","file:///a"}) check(!ConnectionPolicy.origin(bad));
    String legacy="http://10.225.84.19:"+WebPort.LEGACY_PORT;
    check(WebPort.PORT==4561); check(WebPort.PORT!=WebPort.LEGACY_PORT);
    check(!ConnectionPolicy.origin(legacy)); check(ConnectionPolicy.previousOrigin(legacy)); check(ConnectionPolicy.previousOrigin(old));
    check(!ConnectionPolicy.previousOrigin("http://8.8.8.8:"+WebPort.LEGACY_PORT)); check(!ConnectionPolicy.previousOrigin(legacy+"/"));
    check(ConnectionPolicy.previousOriginsForAddress("10.225.84.19").equals(java.util.Arrays.asList(old,legacy)));
    check(ConnectionPolicy.previousOriginsForAddress("").isEmpty());
    check(ConnectionPolicy.previousOriginsForAddress("8.8.8.8").isEmpty());
    String legacyProof=ConnectionPolicy.proof(token,nonce,legacy,next);
    check(ConnectionPolicy.verify(token,nonce,legacy,next,legacyProof));
    check(!ConnectionPolicy.verify(token,nonce,next,legacy,ConnectionPolicy.proof(token,nonce,next,legacy)));
    String proof=ConnectionPolicy.proof(token,nonce,old,next);
    check(ConnectionPolicy.verify(token,nonce,old,next,proof));
    check(!ConnectionPolicy.verify(token,ConnectionPolicy.nonce(),old,next,proof));
    check(!ConnectionPolicy.verify(token,nonce,next,old,proof));
    check(!ConnectionPolicy.verify(ConnectionPolicy.nonce(),nonce,old,next,proof));
    check(!ConnectionPolicy.verify(token,nonce,old,next,"bad"));
    check(!ConnectionPolicy.identifier(token).equals(ConnectionPolicy.digest(token)));
    // Shared Python/Java protocol vector, including UTF-8 encoding of the hex digest.
    check(ConnectionPolicy.identifier("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa").equals("eb64db39233b0ababf39976672ee3877bde4d18a79cbb8ae1dd2c0da96659bfb"));
    System.out.println("Connection policy checks passed: "+checks);
  }
}

import com.hazelcast.client.HazelcastClient;
import com.hazelcast.client.config.ClientConfig;
import com.hazelcast.core.HazelcastInstance;
import com.hazelcast.jet.pipeline.Pipeline;
import com.hazelcast.jet.pipeline.Sinks;
import com.hazelcast.jet.pipeline.Sources;
import com.hazelcast.map.IMap;

/** A small client for persistence and Jet checks in a disposable test cluster. */
public final class MapProbe {
    public static void main(String[] args) {
        ClientConfig config = new ClientConfig();
        config.setClusterName("dev");
        config.getNetworkConfig().setSmartRouting(false).addAddress(args[0]);
        config.setProperty("hazelcast.logging.type", "none");
        HazelcastInstance client = HazelcastClient.newHazelcastClient(config);
        try {
            IMap<String, String> map = client.getMap("image-probe");
            switch (args[1]) {
                case "put":
                    map.put("probe", args[2]);
                    break;
                case "get":
                    String actual = map.get("probe");
                    if (!args[2].equals(actual)) {
                        throw new AssertionError("Expected " + args[2] + ", got " + actual);
                    }
                    break;
                case "jet":
                    Pipeline pipeline = Pipeline.create();
                    pipeline.readFrom(Sources.<String, String>map("image-probe"))
                            .writeTo(Sinks.map("image-probe-output"));
                    client.getJet().newJob(pipeline).join();
                    if (!map.get("probe").equals(client.getMap("image-probe-output").get("probe"))) {
                        throw new AssertionError("Jet output differs from input");
                    }
                    break;
                default:
                    throw new IllegalArgumentException("Expected put, get, or jet");
            }
            System.out.println("PASS " + args[1]);
        } finally {
            client.shutdown();
        }
    }
}

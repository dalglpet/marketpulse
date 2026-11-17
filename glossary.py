"""
Beginner glossary.

These definitions are written by hand, not by the LLM, so they are always
accurate. The browser underlines any of these terms wherever they appear in a
summary and shows the definition on hover or tap.

Each entry: "Display term": ("definition", [other spellings to match]).
"""

GLOSSARY: dict[str, tuple[str, list[str]]] = {
    # ---- Market basics ----
    "index": (
        "A basket of stocks tracked as one number, used to measure how a part "
        "of the market is doing. The S&P 500 and the Dow are indexes.",
        ["indexes", "indices"],
    ),
    "S&P 500": (
        "An index of 500 of the largest US companies. It is the standard "
        "yardstick for \"the US stock market\".",
        [],
    ),
    "Dow": (
        "The Dow Jones Industrial Average: 30 large, well-known US companies. "
        "The oldest and most quoted index, though it covers far fewer "
        "companies than the S&P 500.",
        ["Dow Jones Industrial Average", "Dow Jones"],
    ),
    "Nasdaq": (
        "The Nasdaq Composite: thousands of stocks listed on the Nasdaq "
        "exchange, dominated by technology companies.",
        ["Nasdaq Composite"],
    ),
    "Russell 2000": (
        "An index of 2,000 smaller US companies. Small companies are more "
        "sensitive to the US economy and to borrowing costs.",
        [],
    ),
    "ETF": (
        "Exchange-traded fund: a single share that holds a whole basket of "
        "investments, so buying one share spreads money across many companies.",
        ["ETFs", "exchange-traded fund", "exchange-traded funds"],
    ),
    "sector": (
        "A group of companies in the same line of business, such as "
        "technology, energy, or health care. The S&P 500 is split into 11.",
        ["sectors"],
    ),
    "mega-cap": (
        "The very largest companies by total value, such as Apple, Microsoft "
        "and Nvidia. Because indexes are weighted by size, a few mega-caps "
        "can move the whole market.",
        ["mega-caps", "megacap", "megacaps", "mega cap", "mega caps"],
    ),
    "small-cap": (
        "Smaller public companies. They tend to rise and fall more sharply "
        "than large ones.",
        ["small-caps", "small caps", "small cap"],
    ),
    "market cap": (
        "Market capitalization: what a whole company (or coin) is worth, "
        "calculated as its price times the number of shares or coins.",
        ["market capitalization", "market value"],
    ),
    "blue-chip": (
        "A large, long-established, financially sound company.",
        ["blue chip", "blue-chips", "blue chips"],
    ),
    "shares": (
        "Small slices of ownership in a company. Owning a share means owning "
        "a tiny piece of the business.",
        [],
    ),
    "volume": (
        "How many shares or contracts changed hands. High volume means a "
        "move had a lot of traders behind it.",
        ["trading volume"],
    ),
    "liquidity": (
        "How easily something can be bought or sold without moving its price. "
        "Thinly traded markets are \"illiquid\" and jump around more.",
        [],
    ),
    # ---- Moves and moods ----
    "volatility": (
        "How sharply prices swing up and down. High volatility means bigger, "
        "less predictable daily moves.",
        ["volatile"],
    ),
    "VIX": (
        "The \"fear gauge\". It measures how big a swing traders expect in the "
        "S&P 500 over the next month. Below about 15 is calm; above 30 is "
        "fearful.",
        ["fear gauge", "volatility index"],
    ),
    "rally": (
        "A sustained rise in prices.",
        ["rallied", "rallies", "rallying"],
    ),
    "sell-off": (
        "A rapid, broad drop in prices as many investors sell at once.",
        ["selloff", "sell-offs", "selloffs", "sold off"],
    ),
    "correction": (
        "A drop of 10% or more from a recent peak. Common and usually "
        "temporary.",
        ["corrections"],
    ),
    "bear market": (
        "A drop of 20% or more from a recent peak, usually lasting months.",
        ["bear markets"],
    ),
    "bull market": (
        "A long stretch of generally rising prices.",
        ["bull markets"],
    ),
    "bullish": (
        "Expecting prices to rise.",
        [],
    ),
    "bearish": (
        "Expecting prices to fall.",
        [],
    ),
    "risk-on": (
        "A mood where investors feel confident and buy riskier things such as "
        "tech stocks, small companies and crypto.",
        ["risk on", "risk appetite"],
    ),
    "risk-off": (
        "A mood where investors get cautious and move toward safer things "
        "such as bonds, gold, and steady defensive companies.",
        ["risk off", "risk aversion"],
    ),
    "rotation": (
        "Money moving out of one group of stocks and into another, for "
        "example out of technology and into utilities.",
        ["sector rotation", "rotated", "rotating", "rotate"],
    ),
    "defensive": (
        "Companies whose business holds up in any economy, such as utilities, "
        "groceries and health care. Investors favor them when nervous.",
        ["defensives", "defensive stocks", "defensive sectors"],
    ),
    "cyclical": (
        "Companies whose profits rise and fall with the economy, such as "
        "banks, airlines and manufacturers.",
        ["cyclicals", "cyclical stocks", "cyclical sectors"],
    ),
    "growth stocks": (
        "Companies expected to grow profits quickly, often in technology. "
        "Their prices depend heavily on the future, so higher interest rates "
        "hit them hardest.",
        ["growth stock", "growth sectors"],
    ),
    "breadth": (
        "How many stocks or sectors are taking part in a move. A rally with "
        "broad participation is seen as healthier than one led by a few names.",
        ["market breadth"],
    ),
    "52-week high": (
        "The highest price in the past year. Being near it signals strength; "
        "being far below shows how much has been lost.",
        ["52-week low", "52-week range"],
    ),
    "year to date": (
        "Since January 1 of this year.",
        ["year-to-date", "YTD"],
    ),
    "futures": (
        "Contracts to buy or sell something at a set price on a later date. "
        "Stock index futures trade overnight, so they hint at how the market "
        "may open.",
        ["stock futures", "index futures"],
    ),
    "safe haven": (
        "An investment people buy when worried, expecting it to hold its "
        "value: gold, US government bonds, the dollar.",
        ["safe-haven", "safe havens"],
    ),
    # ---- Economy and rates ----
    "Federal Reserve": (
        "The US central bank, often just \"the Fed\". It sets short-term "
        "interest rates to keep inflation and unemployment in check.",
        ["the Fed", "Fed"],
    ),
    "interest rates": (
        "The cost of borrowing money. Higher rates make loans and mortgages "
        "pricier, slow the economy, and usually weigh on stock prices.",
        ["interest rate", "rate hike", "rate hikes", "rate cut", "rate cuts",
         "borrowing costs"],
    ),
    "inflation": (
        "How fast prices for everyday goods and services are rising. High "
        "inflation tends to push interest rates up.",
        [],
    ),
    "CPI": (
        "Consumer Price Index: the main monthly measure of US inflation.",
        ["Consumer Price Index"],
    ),
    "Treasury yield": (
        "The interest rate the US government pays on its debt. The 10-year "
        "yield influences mortgage and business loan rates, and rising yields "
        "make bonds more attractive compared with stocks.",
        ["Treasury yields", "yields", "yield", "bond yields", "10-year yield",
         "10-year Treasury yield"],
    ),
    "bonds": (
        "Loans to a government or company that pay regular interest. Seen as "
        "steadier than stocks.",
        ["bond", "Treasuries", "Treasurys"],
    ),
    "recession": (
        "A sustained period when the economy shrinks: businesses earn less "
        "and unemployment rises.",
        [],
    ),
    "GDP": (
        "Gross domestic product: the total value of everything a country "
        "produces. The broadest measure of economic growth.",
        ["gross domestic product"],
    ),
    "jobs report": (
        "The monthly US government report on hiring and unemployment. A key "
        "signal for where interest rates may go.",
        ["payrolls", "nonfarm payrolls"],
    ),
    "tariffs": (
        "Taxes on imported goods. They can raise costs for companies and "
        "prices for shoppers.",
        ["tariff"],
    ),
    "earnings": (
        "A company's profit, reported every three months. Results that beat "
        "or miss expectations often move the stock sharply.",
        ["earnings report", "earnings reports", "quarterly results"],
    ),
    "guidance": (
        "A company's own forecast for its future sales and profit. Markets "
        "often react more to guidance than to past results.",
        ["outlook"],
    ),
    "valuation": (
        "How expensive a stock is compared with what the company earns.",
        ["valuations"],
    ),
    "dividend": (
        "A regular cash payment a company makes to its shareholders.",
        ["dividends"],
    ),
    "IPO": (
        "Initial public offering: when a private company first sells shares "
        "to the public on a stock exchange.",
        ["initial public offering"],
    ),
    "hedge": (
        "An investment made to offset possible losses somewhere else, like "
        "insurance.",
        ["hedging", "hedges"],
    ),
    # ---- Crypto ----
    "Bitcoin": (
        "The first and largest cryptocurrency. Its price tends to set the "
        "direction for the rest of the crypto market.",
        ["BTC"],
    ),
    "Ethereum": (
        "The second-largest cryptocurrency and the main network for "
        "blockchain apps. Its coin is called ether.",
        ["ETH", "ether"],
    ),
    "altcoins": (
        "Every cryptocurrency other than Bitcoin. They usually move in the "
        "same direction as Bitcoin, but more violently.",
        ["altcoin", "alts"],
    ),
    "memecoins": (
        "Coins that began as internet jokes, like Dogecoin. Their prices run "
        "on hype, so they show how speculative the mood is.",
        ["memecoin", "meme coin", "meme coins"],
    ),
    "stablecoins": (
        "Crypto tokens designed to stay worth exactly one dollar, used to "
        "move money between exchanges.",
        ["stablecoin"],
    ),
    "blockchain": (
        "A shared public record of transactions kept by a network of "
        "computers instead of a single company.",
        ["blockchains"],
    ),
    "spot ETF": (
        "A fund that holds actual Bitcoin or ether, letting people invest "
        "through a normal brokerage account. Money flowing in or out of these "
        "funds moves crypto prices.",
        ["spot ETFs", "Bitcoin ETF", "Bitcoin ETFs", "ETF inflows",
         "ETF outflows"],
    ),
    "Fear & Greed Index": (
        "A 0 to 100 score of crypto market emotion. Near 0 means extreme fear "
        "(people are selling); near 100 means extreme greed.",
        ["Fear and Greed Index", "Fear & Greed", "Fear and Greed"],
    ),
    "liquidations": (
        "Forced closing of bets made with borrowed money when prices move "
        "against them. Waves of liquidations make price drops steeper.",
        ["liquidation", "liquidated"],
    ),
    "leverage": (
        "Trading with borrowed money. It magnifies both gains and losses.",
        ["leveraged"],
    ),
    "whales": (
        "Holders of very large amounts of a coin, whose trades can move the "
        "price.",
        ["whale"],
    ),
    "dominance": (
        "Bitcoin's share of the total value of all cryptocurrencies. Rising "
        "dominance means money is hiding in Bitcoin rather than riskier coins.",
        ["Bitcoin dominance"],
    ),
    # ---- Prediction markets ----
    "prediction market": (
        "A market where people trade contracts on whether a future event "
        "will happen. The price works as a crowd-sourced probability.",
        ["prediction markets"],
    ),
    "contract": (
        "On Kalshi, a yes/no bet that pays $1 if the event happens and $0 if "
        "it does not. A price of 62 cents implies about a 62% chance.",
        ["contracts"],
    ),
    "implied probability": (
        "The chance of an event that a market price suggests. A contract "
        "trading at 30 cents implies roughly a 30% chance.",
        ["implied odds", "implied chance"],
    ),
    "odds": (
        "The chance traders collectively assign to an outcome, based on the "
        "prices they are willing to pay.",
        [],
    ),
}


def for_client() -> list[dict]:
    """Glossary in the shape the browser wants."""
    return [
        {"term": term, "definition": definition, "aliases": aliases}
        for term, (definition, aliases) in GLOSSARY.items()
    ]

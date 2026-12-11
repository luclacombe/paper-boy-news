"""Tests for post-extraction content filters."""

from __future__ import annotations

import pytest

from paper_boy.filters import (
    check_quality,
    detect_paywall,
    sanitize_html,
    sanitize_html_for_web,
    strip_bbc_related,
    strip_figcaption_paragraph_dupe,
    strip_junk,
    strip_lede_dupe,
    strip_sciencedaily_metadata,
    strip_section_junk,
    strip_trailing_junk,
)


# --- strip_junk (parametrized) ---


class TestStripJunk:
    @pytest.mark.parametrize("junk_text", [
        "Advertisement",
        "ADVERTISEMENT",
        "Follow us on Twitter",
        "Follow us on Facebook",
        "Follow us on Twitter @BBCAfrica, on Facebook at BBC Africa or on Instagram at bbcafrica",
        "Go to BBCAfrica.com for more news from the African continent.",
        "Go to bbc.com for more",
        "Sign up for our daily newsletter",
        "Sign up to Morning Edition",
        "Subscribe to our newsletter",
        "Related articles",
        "Related article",
        "You may also be interested in",
        "More from Technology",
        "Read more:",
        "Share this article",
        "Share on Twitter",
        "Power up with unlimited access to WIRED. Get best-in-class reporting. Subscribe Today.",
        "Breaking space news, the latest updates on rocket launches!",
        "You are now subscribed",
        "Your newsletter sign-up was successful",
        "Want to add more newsletters?",
        "Enjoying our latest content and features",
        "Access the most recent journalism from our team",
        "Explore the latest features and updates",
        "Thank you for visiting nature.com and reading our articles",
        "Story Source:",
        "Cite This Page:",
        "CLICK HERE TO DOWNLOAD THE FOX NEWS APP",
        "CLICK HERE FOR MORE SPORTS COVERAGE ON FOXNEWS.COM",
        "CLICK HERE TO SIGN UP FOR OUR LIFESTYLE NEWSLETTER",
        "CLICK HERE TO GET THE FOX NEWS APP",
        "LIKE WHAT YOU'RE READING? CLICK HERE FOR MORE ENTERTAINMENT NEWS",
        "Follow Fox News Digital's sports coverage on X and subscribe to the Fox News Sports Huddle newsletter.",
        # Source-specific preambles
        "Agenda-setting intelligence, analysis and advice for the global fashion community.",
        "These highlights were written by the reporters and editors of ProPublica.",
        "We've lifted the paywall. Foreign Policy's best stories, accessible for all.",
        "Roula Khalaf, Editor of the FT, selects her favourite stories in this weekly newsletter.",
        "Roula Khalaf selects her favourite stories to read in this newsletter.",
        "Get your daily dose of health and medicine every weekday with STAT's free newsletter Morning Rounds. Sign up here.",
        "Good morning and welcome to The Downshift, your daily briefing.",
        # Navigation CTAs
        "Go Deeper: Fashion Sustainability Report 2026",
        "Learn more: How AI Is Reshaping Fashion Design",
        # Guardian sign-up variant
        "Sign up: AU Breaking News email",
        # NPR newsletter
        "You're reading the Up First newsletter. Subscribe here to get it delivered to your inbox.",
        "Good morning. You're reading the Up First newsletter. Subscribe here to get it delivered to your inbox, and listen to the Up First podcast for all the news you need to start your day.",
        "This newsletter was edited by Suzanne Nuyen.",
        # Post metadata
        "This post originally published at March 9 at 6:56 p.m. PT",
        "Materials provided by MIT. Note: Content may be edited for style and length.",
        # BBC solicitation
        "If you have information about this story that you would like to share, please email us.",
        # AP separator
        "___",
        # Wired
        "In Your Inbox: For dispatches from the intersection of tech and culture.",
        "What Say You? Let us know what you think about this article in the comments below.",
        # Kiplinger
        "Profit and prosper with the best of expert advice on investing and taxes.",
        # Donation/partnership
        "This coverage is made possible through a partnership between Grist and The Texas Tribune.",
        "If you've ever considered going solar, there's no better time than right now.",
        # Free newsletter label
        "Free newsletter",
        # Space.com ad break / comment system (Batch 9)
        "Article continues below",
        "You must confirm your public display name before commenting",
        "Please logout and then login again, you will then be prompted to enter your display name.",
        # FT myFT Digest (Batch 9)
        "Simply sign up to the US Morning Briefing myFT Digest -- delivered directly to your inbox.",
        # Bloomberg podcast (Batch 9)
        "Subscribe to the Bloomberg Daybreak Podcast on Apple, Spotify and other Podcast Platforms",
        # Politico Playbook (Batch 9)
        "Like this content? Consider signing up for POLITICO's Playbook newsletter.",
        # Kiplinger subscription CTA (Batch 8)
        "Become a smarter, better informed investor. Subscribe from just $24.99, plus get up to 4 Special Issues",
        # Kiplinger mid-article newsletter CTA (Batch 8) — matches any "Sign up for [X], our free [Y] newsletter"
        "Looking for more timely stock market news to help gauge the health of your portfolio? Sign up for Closing Bell, our free newsletter that's delivered straight to your inbox at the close of each trading day.",
        "Looking for expert tips to grow and preserve your wealth? Sign up for Adviser Intel, our free, twice-weekly newsletter.",
        # Kiplinger Adviser Intel heading/boilerplate (Batch 8)
        "About Adviser Intel",
        "The author of this article is a participant in Kiplinger\u2019s Adviser Intel program, a curated network of trusted financial professionals who share expert insights on wealth building and preservation.",
        # Kiplinger newsletter/magazine CTAs (Batch 8)
        "Get practical help to make better financial decisions in your everyday life, from spending to savings on top deals. Subscribe to Kiplinger\u2019s free newsletter, A Step Ahead.",
        "Note: This item first appeared in Kiplinger Personal Finance Magazine, a monthly, trustworthy source of advice and guidance. Subscribe to help you make more money and keep more of the money you make here.",
        "Pack your bags and earn rewards. Kiplinger chose the best travel rewards cards for airline, hotel and other perks to help you save money.",
        "Interested in more information for financial professionals? Sign up for Kiplinger\u2019s twice-monthly free newsletter, Adviser Intel.",
        "From just $107.88 $24.99 for Kiplinger Personal Finance",
        # AP philanthropy boilerplate (Batch 11)
        "The Associated Press' climate and environmental coverage receives financial support from multiple private foundations. AP is solely responsible for all content.",
        # Electrek FTC disclosure (Batch 11)
        "FTC: We use income earning auto affiliate links. More.",
        # SciAm email CTA (Batch 11)
        "We'd love to hear from you! E-mail us at games@sciam.com to share your experience.",
        # Morning Brew newsletter CTA (Batch 11)
        "Marketing Brew informs marketing pros of the latest on brand strategy, social media, and ad tech.",
        # Eater sponsored content label (Batch 11)
        "Partner content from Apple Card",
        # FT on-site newsletter preamble (Batch 12)
        "This article is an on-site version of our FirstFT newsletter. Subscribers can sign up here to get it delivered to their inbox.",
        # BoF runway gallery artifacts (Batch 14)
        "0 of 44",
        "23 of 44",
        "Balenciaga AW26 look 1. (Launchmetrics.com/Spotlight)",
        # Guardian newsletter embed marker + letters footer (Build 8 audit)
        "after newsletter promotion",
        "skip past newsletter promotion",
        "Do you have an opinion on the issues raised in this article? If you would like to submit a response of up to 300 words by email to be considered for publication in our letters section, please click here.",
        # Fox News / OutKick app + podcast CTAs (Build 8 audit)
        "OUTKICK IS NOW AVAILABLE ON THE FOX NEWS APP: CLICK HERE TO DOWNLOAD",
        "OUTKICK IS NOW ON THE FOX APP: CLICK HERE TO DOWNLOAD",
        "GET FOX BUSINESS ON THE GO BY CLICKING HERE",
        "THE CRAIG CARTON SHOW–UNFILTERED, UNAPOLOGETIC AND UNMISSABLE. DOWNLOAD HIS DAILY PODCAST NOW!",
        # The Conversation inline related links (Build 8 audit)
        "Read more: What is a GPU? An expert explains the chips powering the AI boom, and why they’re worth trillions",
        "Read more: Israel election by the numbers: who might form the next government?",
    ])
    def test_removes_junk_paragraph(self, junk_text):
        html = f"<p>Good content here.</p><p>{junk_text}</p>"
        result = strip_junk(html)
        assert junk_text not in result
        assert "Good content" in result

    @pytest.mark.parametrize("safe_text", [
        "The company decided to share this article with investors before the earnings call.",
        "The advertisement industry is worth billions.",
        "Click here to see the full report on the government website.",
        "The company provided materials for the research project.",
        "She decided to sign up for the marathon next month.",
        "The editor originally published the story in 2020.",
        # Batch 9 — contextual uses that must NOT be stripped
        "The article continues below the fold with more analysis.",
        "Users must confirm their identity before accessing the system.",
        "She decided to subscribe to the Bloomberg Terminal for market data.",
        # Build 8 audit — contextual uses that must NOT be stripped
        "The interview aired on the Fox News app on Sunday, and viewers responded within minutes to the remarks.",
        "Readers who were after newsletter promotions this week found the offers had expired.",
        "To take the rest of FP’s weekly international news quiz, click here, or sign up to be alerted when a new one is published.",
        "Read more: " + "the committee published a detailed rebuttal that ran to several pages, " * 5,
    ])
    def test_preserves_contextual_mentions(self, safe_text):
        html = f"<p>{safe_text}</p>"
        result = strip_junk(html)
        assert safe_text[:30] in result

    def test_removes_div_junk(self):
        html = "<p>Story.</p><div>Advertisement</div>"
        result = strip_junk(html)
        assert "Advertisement" not in result

    def test_junk_with_inner_tags(self):
        html = '<p><strong>Follow us on</strong> <a href="#">Twitter</a></p>'
        result = strip_junk(html)
        assert "Follow us on" not in result

    def test_preserves_good_content_around_junk(self):
        html = "<p>Good content here.</p><p>Advertisement</p><p>More content.</p>"
        result = strip_junk(html)
        assert "Good content" in result
        assert "More content" in result


# --- strip_sciencedaily_metadata ---


class TestStripScienceDailyMetadata:
    def test_removes_metadata_list(self):
        html = (
            '<ul><li>Date:</li><li>March 9, 2026</li>'
            '<li>Source:</li><li>MIT</li>'
            '<li>Summary:</li><li>Scientists found...</li>'
            '<li>Share:</li><li/></ul>'
            '<p>The actual article content.</p>'
        )
        result = strip_sciencedaily_metadata(html)
        assert "Date:" not in result
        assert "Source:" not in result
        assert "actual article content" in result

    def test_preserves_normal_lists(self):
        html = "<ul><li>Point one</li><li>Point two</li></ul>"
        result = strip_sciencedaily_metadata(html)
        assert result == html

    def test_preserves_list_with_date_only(self):
        """Should not match if Source: is missing."""
        html = "<ul><li>Date:</li><li>March 9</li></ul>"
        result = strip_sciencedaily_metadata(html)
        assert result == html

    def test_removes_story_source_trailing(self):
        """Story Source / Journal Reference / Cite This Page trailing blocks."""
        html = (
            "<p>Article content here.</p>"
            "<p>Story Source:</p>"
            "<p>Materials provided by MIT.</p>"
            "<p>Journal Reference:</p>"
            "<ul><li>Smith et al. Nature, 2026</li></ul>"
            "<p>Cite This Page:</p>"
        )
        result = strip_sciencedaily_metadata(html)
        assert "Article content" in result
        assert "Story Source:" not in result
        assert "Journal Reference:" not in result
        assert "Cite This Page:" not in result

    def test_preserves_content_before_story_source(self):
        html = "<p>First paragraph.</p><p>Second paragraph.</p><p>Story Source:</p><p>MIT</p>"
        result = strip_sciencedaily_metadata(html)
        assert "First paragraph" in result
        assert "Second paragraph" in result
        assert "Story Source:" not in result

    def test_removes_journal_references_plural(self):
        """Plural 'Journal References:' variant."""
        html = (
            "<p>Article content here.</p>"
            "<p>Journal References:</p>"
            "<ul><li>Smith et al. 2026</li><li>Jones et al. 2025</li></ul>"
        )
        result = strip_sciencedaily_metadata(html)
        assert "Article content" in result
        assert "Journal References:" not in result


# --- strip_bbc_related ---


class TestStripBbcRelated:
    def test_removes_related_topics_section(self):
        html = (
            "<p>Article content.</p>"
            "<h2>Related topics</h2>"
            "<ul><li>Published17 October 2025</li>"
            '<li><figure><img src="img.jpg" alt="test"/></figure></li></ul>'
        )
        result = strip_bbc_related(html)
        assert "Article content" in result
        assert "Related topics" not in result
        assert "Published17" not in result

    def test_preserves_content_without_related(self):
        html = "<p>Normal content.</p><h2>Analysis</h2><p>More content.</p>"
        result = strip_bbc_related(html)
        assert result == html

    def test_case_insensitive(self):
        html = "<p>Content.</p><h2>RELATED TOPICS</h2><ul><li>stuff</li></ul>"
        result = strip_bbc_related(html)
        assert "RELATED TOPICS" not in result


# --- strip_section_junk (stub — no-op with empty rules) ---


class TestStripSectionJunk:
    def test_removes_read_this_next_section(self):
        html = (
            "<p>Article content.</p>"
            "<h2>Read this next</h2>"
            "<ul><li>Related article 1</li><li>Related article 2</li></ul>"
        )
        result = strip_section_junk(html)
        assert "Article content" in result
        assert "Read this next" not in result
        assert "Related article" not in result

    def test_removes_recommended_stories(self):
        html = (
            "<p>Article content.</p>"
            "<h2>Recommended Stories</h2>"
            "<ul><li>Story 1</li></ul>"
            "<p>More junk.</p>"
        )
        result = strip_section_junk(html)
        assert "Article content" in result
        assert "Recommended Stories" not in result

    def test_recommended_stories_preserves_content_after_next_heading(self):
        """Al Jazeera fix: to_next_heading scope keeps content past next heading."""
        html = (
            "<p>Main article body.</p>"
            "<h3>Recommended Stories</h3>"
            "<ul><li>Rec 1</li></ul>"
            "<h2>Analysis</h2>"
            "<p>Important analysis content.</p>"
        )
        result = strip_section_junk(html)
        assert "Main article body" in result
        assert "Recommended Stories" not in result
        assert "Rec 1" not in result
        assert "Analysis" in result
        assert "Important analysis content" in result

    def test_removes_contact_us_to_next_heading(self):
        html = (
            "<p>Content.</p>"
            "<h4>Contact Us</h4>"
            "<p>You can reach us at tips@example.com or on Signal.</p>"
            "<h2>Related Stories</h2>"
            "<p>More content here.</p>"
        )
        result = strip_section_junk(html)
        assert "Content." in result
        assert "Contact Us" not in result
        assert "Signal" not in result
        assert "Related Stories" in result
        assert "More content here" in result

    def test_removes_got_a_tip_section(self):
        html = (
            "<p>Article text.</p>"
            "<h4>Got a Tip?</h4>"
            "<p>Send tips to tips@wired.com</p>"
            "<h3>Next Section</h3>"
            "<p>More article.</p>"
        )
        result = strip_section_junk(html)
        assert "Article text" in result
        assert "Got a Tip" not in result
        assert "Next Section" in result

    def test_removes_newsletter_signup_block(self):
        """New Scientist pattern: h4 Sign up to [Name] + up to 3 siblings."""
        html = (
            "<p>Science content.</p>"
            "<h4>Sign up to Our Human Story</h4>"
            "<p>Get the latest discoveries about human evolution.</p>"
            "<figure><figcaption>New Scientist</figcaption></figure>"
            "<p>More science content that should be kept.</p>"
            "<p>Even more content that should also survive.</p>"
        )
        result = strip_section_junk(html)
        assert "Science content" in result
        assert "Sign up to" not in result
        assert "human evolution" not in result  # within 3 siblings
        # 4th sibling should survive the bounded strip
        assert "Even more content" in result

    def test_newsletter_signup_stops_at_heading(self):
        """next_3 scope still stops at headings even before limit."""
        html = (
            "<p>Content.</p>"
            "<h4>Sign up to Weekly</h4>"
            "<p>Description.</p>"
            "<h3>Next Section</h3>"
            "<p>Preserved.</p>"
        )
        result = strip_section_junk(html)
        assert "Sign up to" not in result
        assert "Description" not in result
        assert "Next Section" in result
        assert "Preserved" in result

    def test_preserves_content_with_no_matching_headings(self):
        html = "<p>Content.</p><h2>Analysis</h2><p>More content.</p>"
        result = strip_section_junk(html)
        assert "Analysis" in result
        assert "More content" in result

    def test_removes_what_were_reading(self):
        html = (
            "<p>Newsletter content.</p>"
            "<h2>What we're reading</h2>"
            "<ul><li>Link 1</li><li>Link 2</li></ul>"
        )
        result = strip_section_junk(html)
        assert "Newsletter content" in result
        assert "What we" not in result
        assert "Link 1" not in result

    def test_removes_behind_the_scenes(self):
        """Rolling Stone production credits stripped from heading onward."""
        html = (
            "<p>The interview concluded with a discussion about her next album.</p>"
            "<h2>Behind the Scenes</h2>"
            "<h5>Photographs by Dario Calmese</h5>"
            "<p>Styling by Solange Franklin. Hair by Jawara. Makeup by Priscilla Ono.</p>"
        )
        result = strip_section_junk(html)
        assert "interview concluded" in result
        assert "Behind the Scenes" not in result
        assert "Styling by" not in result

    def test_removes_top_comment_by(self):
        """Electrek reader comments stripped, next heading preserved."""
        html = (
            "<p>Tesla reported strong quarterly deliveries.</p>"
            "<h2>Top comment by EV_Wisconsin</h2>"
            "<p>Great to see the numbers improving quarter over quarter.</p>"
            "<h2>Related Articles</h2>"
            "<p>More EV news.</p>"
        )
        result = strip_section_junk(html)
        assert "Tesla reported" in result
        assert "Top comment by" not in result
        assert "EV_Wisconsin" not in result
        assert "Related Articles" in result
        assert "More EV news" in result

    def test_removes_kiplinger_signup_heading(self):
        """Kiplinger 'Sign up for Kiplinger's Free Newsletters' heading."""
        html = (
            "<p>Investment advice.</p>"
            "<h2>Sign up for Kiplinger's Free Newsletters</h2>"
            "<p>Profit and prosper with expert advice.</p>"
            "<h2>Market Analysis</h2>"
            "<p>Stocks fell today.</p>"
        )
        result = strip_section_junk(html)
        assert "Investment advice" in result
        assert "Sign up for Kiplinger" not in result
        assert "Market Analysis" in result
        assert "Stocks fell today" in result

    def test_strip_sciam_subscription_nag(self):
        """SciAm 'On supporting science journalism' heading + paragraph stripped."""
        html = (
            "<p>Article content before the nag.</p>"
            "<h2>On supporting science journalism</h2>"
            "<p>If you're enjoying this article, consider supporting our award-winning "
            "journalism by subscribing.</p>"
            "<p>Article content continues after.</p>"
        )
        result = strip_section_junk(html)
        assert "On supporting science journalism" not in result
        assert "consider supporting" not in result
        assert "Article content before" in result
        assert "Article content continues" in result

    def test_strip_icn_donation_block_h3(self):
        """ICN 'This story is funded by readers like you' + everything after stripped."""
        html = (
            "<p>The EPA announced new regulations on Tuesday.</p>"
            "<p>Environmental groups praised the decision.</p>"
            "<h3>This story is funded by readers like you.</h3>"
            "<p>Our nonprofit newsroom provides award-winning climate coverage.</p>"
            "<p>Donate Now</p>"
            "<h2>About This Story</h2>"
            "<p>Inside Climate News is a Pulitzer Prize-winning nonprofit.</p>"
        )
        result = strip_section_junk(html)
        assert "EPA announced" in result
        assert "groups praised" in result
        assert "This story is funded" not in result
        assert "Donate Now" not in result
        assert "About This Story" not in result
        assert "Pulitzer" not in result

    def test_strip_icn_about_this_story(self):
        """ICN 'About This Story' heading alone triggers to_end strip."""
        html = (
            "<p>Scientists warned of rising sea levels.</p>"
            "<h2>About This Story</h2>"
            "<p>Inside Climate News is a nonprofit news organization.</p>"
            "<p>Make a tax-deductible donation today.</p>"
            "<p>Thank you,</p>"
        )
        result = strip_section_junk(html)
        assert "sea levels" in result
        assert "About This Story" not in result
        assert "tax-deductible" not in result

    def test_strip_morning_brew_cta(self):
        """Morning Brew 'Get marketing news' CTA block stripped."""
        html = (
            "<p>The campaign generated a 35% increase in engagement.</p>"
            "<h3>Get marketing news you'll actually want to read</h3>"
            "<p>Marketing Brew informs marketing pros of the latest on brand strategy.</p>"
            "<figure><img src='brew.png'/></figure>"
            "<p>New developments in social media advertising emerged this week.</p>"
        )
        result = strip_section_junk(html)
        assert "Get marketing news" not in result
        assert "Marketing Brew informs" not in result
        assert "campaign generated" in result
        assert "social media advertising" in result

    def test_strip_kiplinger_subscription_block(self):
        """Kiplinger 'From just...' subscription heading + block stripped."""
        html = (
            "<p>Investors should consider tax-loss harvesting strategies.</p>"
            "<h2>From just $24.99 for Kiplinger Personal Finance</h2>"
            "<p>Get the best of Kiplinger delivered to your inbox.</p>"
            "<figure><img src='logo.png'/><figcaption>Kiplinger</figcaption></figure>"
            "<p>The market outlook for Q2 remains uncertain.</p>"
        )
        result = strip_section_junk(html)
        assert "From just" not in result
        assert "best of Kiplinger" not in result
        assert "tax-loss harvesting" in result
        assert "market outlook" in result

    def test_removes_related_content_to_end(self):
        """Kiplinger 'Related content' trailing section stripped entirely."""
        html = (
            "<p>Article conclusion.</p>"
            "<h3>Related content</h3>"
            "<ul><li>Article 1</li><li>Article 2</li></ul>"
            "<figure><figcaption>Author Name</figcaption></figure>"
            "<p>Author bio paragraph.</p>"
        )
        result = strip_section_junk(html)
        assert "Article conclusion" in result
        assert "Related content" not in result
        assert "Author bio" not in result


    def test_strip_ft_recommended_newsletters(self):
        """FT 'Recommended newsletters for you' footer stripped."""
        html = (
            "<p>The Bank of England held rates steady at 4.5%.</p>"
            "<h2>Recommended newsletters for you</h2>"
            "<p>FirstFT — Start your day with a global briefing.</p>"
            "<p>Unhedged — Markets analysis from Robert Armstrong.</p>"
        )
        result = strip_section_junk(html)
        assert "Bank of England" in result
        assert "Recommended newsletters" not in result
        assert "FirstFT" not in result

    def test_strip_fstoppers_community_cta(self):
        """Fstoppers 'Join the Fstoppers community for free' heading + perks list stripped."""
        html = (
            "<p>The lens ships in December for $599.</p>"
            "<h3>Join the Fstoppers community for free</h3>"
            "<ul><li>Post comments and join in the discussions</li>"
            "<li>Browse the site ad-free</li></ul>"
            "<p>Final paragraph of the review.</p>"
        )
        result = strip_section_junk(html)
        assert "ships in December" in result
        assert "Join the Fstoppers" not in result
        assert "Browse the site ad-free" not in result
        assert "Final paragraph" in result



# --- strip_trailing_junk (stub — no-op with empty rules) ---


class TestStripTrailingJunk:
    def test_strips_reuters_byline_credit(self):
        """Reuters wire bylines are trailing metadata — now stripped."""
        html = (
            "<p>Article content here.</p>"
            "<p>Final paragraph of story.</p>"
            "<small>Reporting by John Smith; editing by Jane Doe</small>"
        )
        result = strip_trailing_junk(html)
        assert "Reporting by" not in result
        assert "Final paragraph" in result

    def test_removes_got_a_tip_trailing(self):
        html = (
            "<p>Article text.</p>"
            "<p>Got a tip? tips@thedrive.com</p>"
        )
        result = strip_trailing_junk(html)
        assert "Article text" in result
        assert "Got a tip" not in result

    def test_preserves_content_with_no_trailing_junk(self):
        html = "<p>First.</p><p>Second.</p><p>Third.</p>"
        result = strip_trailing_junk(html)
        assert "First" in result
        assert "Second" in result
        assert "Third" in result

    def test_removes_ap_section_link(self):
        html = (
            "<p>Story conclusion.</p>"
            "<p>AP Sports: https://apnews.com/sports</p>"
        )
        result = strip_trailing_junk(html)
        assert "Story conclusion" in result
        assert "AP Sports" not in result

    def test_strip_reuters_byline_tail(self):
        """Reuters 'Reporting by X; editing by Y' trailing metadata stripped."""
        html = (
            "<p>Article content paragraph one.</p>"
            "<p>Article content paragraph two.</p>"
            "<p>Reporting by John Smith in London; editing by Jane Doe</p>"
        )
        result = strip_trailing_junk(html)
        assert "Reporting by John Smith" not in result
        assert "Article content paragraph two" in result

    def test_strip_dw_edited_by(self):
        """DW 'Edited by: Name' trailing metadata stripped."""
        html = (
            "<p>Article content about trade policy.</p>"
            "<p>Edited by: Hardy Graupner</p>"
        )
        result = strip_trailing_junk(html)
        assert "Edited by" not in result
        assert "trade policy" in result

    def test_strip_additional_reporting(self):
        """FT 'Additional reporting by' trailing metadata stripped."""
        html = (
            "<p>The markets reacted sharply to the announcement.</p>"
            "<p>Additional reporting by Tom Wilson in New York</p>"
        )
        result = strip_trailing_junk(html)
        assert "Additional reporting" not in result
        assert "markets reacted" in result

    def test_strip_ap_author_bio(self):
        """AP author bio + social links stripped from article end."""
        html = (
            "<p>The investigation revealed new details about the program.</p>"
            "<p>David Bauder writes about the intersection of media and "
            "entertainment for the AP. Follow him at http://x.com/dbauder</p>"
        )
        result = strip_trailing_junk(html)
        assert "David Bauder writes" not in result
        assert "investigation revealed" in result

    def test_strip_petapixel_image_credits(self):
        """PetaPixel 'Image credits:' trailing paragraph stripped."""
        html = (
            "<p>The new camera sensor represents a significant advancement.</p>"
            "<p>Image credits: ESA/DLR/FU Berlin</p>"
        )
        result = strip_trailing_junk(html)
        assert "Image credits" not in result
        assert "camera sensor" in result

    def test_strip_spacecom_author_bio(self):
        """Space.com author bio trailing paragraph stripped."""
        html = (
            "<p>The eclipse will be visible across North America.</p>"
            "<p>Joe Rao is Space.com's skywatching columnist. He has been writing about "
            "astronomy since 1975.</p>"
        )
        result = strip_trailing_junk(html)
        assert "Joe Rao is Space" not in result
        assert "eclipse" in result

    def test_strip_correction_note(self):
        """Trailing 'Correction:' note stripped."""
        html = (
            "<p>The policy was enacted in 2024.</p>"
            "<p>Correction: This story originally misstated the number of affected states.</p>"
        )
        result = strip_trailing_junk(html)
        assert "Correction:" not in result
        assert "policy" in result

    def test_strip_bof_byline(self):
        """BoF 'By Author Name' trailing byline stripped."""
        html = (
            "<p>The collection drew on vintage tailoring influences.</p>"
            "<p>By Imran Amed</p>"
        )
        result = strip_trailing_junk(html)
        assert "By Imran Amed" not in result
        assert "vintage tailoring" in result

    def test_strip_bof_byline_multiple_authors(self):
        """BoF multi-author byline stripped."""
        html = (
            "<p>The industry is evolving rapidly.</p>"
            "<p>By Diana Tsui, Lauren Sherman</p>"
        )
        result = strip_trailing_junk(html)
        assert "By Diana" not in result
        assert "industry" in result

    def test_preserves_by_in_editorial_content(self):
        """Paragraphs starting with 'By' in editorial context are preserved."""
        html = (
            "<p>By all accounts, the industry has changed dramatically.</p>"
            "<p>Experts agree the trend will continue.</p>"
        )
        result = strip_trailing_junk(html)
        assert "By all accounts" in result

    def test_handles_html_comments_without_crashing(self):
        """AV Club fix: HTML comments in children must not crash text_content()."""
        html = (
            "<p>Article body text.</p>"
            "<!-- CMS editorial comment -->"
            "<p>Got a tip? tips@example.com</p>"
        )
        result = strip_trailing_junk(html)
        assert "Article body text" in result
        assert "Got a tip" not in result

    def test_preserves_content_around_html_comments(self):
        """HTML comments between content paragraphs are harmless."""
        html = (
            "<p>First paragraph.</p>"
            "<!-- analytics tag -->"
            "<p>Second paragraph.</p>"
        )
        result = strip_trailing_junk(html)
        assert "First paragraph" in result
        assert "Second paragraph" in result


# --- strip_lede_dupe ---


class TestStripLedeDupe:
    def test_removes_reuters_style_lede_duplicate(self):
        """Reuters pattern: <em>Summary</em> <small>By Author</small> <p>Summary</p>."""
        html = (
            "<em>Oil prices rose on Monday as tensions in the Middle East escalated.</em>"
            "<small>By John Smith</small>"
            "<p>Oil prices rose on Monday as tensions in the Middle East escalated.</p>"
            "<p>Brent crude futures gained 1.2% to $82.50 a barrel.</p>"
        )
        result = strip_lede_dupe(html)
        assert "Oil prices rose" in result  # <em> kept
        assert result.count("Oil prices rose") == 1  # duplicate <p> removed
        assert "Brent crude" in result  # rest of article preserved

    def test_removes_reuters_wrapped_em_in_p(self):
        """Reuters actual pattern: <p><em>Summary</em></p> <p><small>By</small></p> <p>Summary</p>."""
        html = (
            "<p><em>Oil prices rose on Monday as tensions in the Middle East escalated.</em></p>"
            "<p><small>By John Smith</small></p>"
            "<p>Oil prices rose on Monday as tensions in the Middle East escalated.</p>"
            "<p>Brent crude futures gained 1.2% to $82.50 a barrel.</p>"
        )
        result = strip_lede_dupe(html)
        assert "Oil prices rose" in result
        assert result.count("Oil prices rose") == 1
        assert "Brent crude" in result

    def test_removes_reuters_with_long_byline(self):
        """Reuters with multi-author byline in <p><small> still deduplicates."""
        html = (
            "<p><em>Iran will fight on and keep the Strait of Hormuz shut as leverage.</em></p>"
            "<p><small>By Parisa Hafezi, Maya Gebeily</small></p>"
            "<p>Iran will fight on and keep the Strait of Hormuz shut as leverage.</p>"
            "<p>More article content here.</p>"
        )
        result = strip_lede_dupe(html)
        assert "Iran will fight" in result
        assert result.count("Iran will fight") == 1
        assert "More article content" in result

    def test_preserves_non_matching_opening(self):
        """Don't strip if <em> and <p> text differ."""
        html = (
            "<em>Summary of the story.</em>"
            "<p>The actual article begins here with different text.</p>"
            "<p>Second paragraph.</p>"
        )
        result = strip_lede_dupe(html)
        assert "actual article" in result
        assert "Second paragraph" in result

    def test_preserves_article_without_leading_em(self):
        """Normal articles without opening <em> are untouched."""
        html = (
            "<p>First paragraph of a normal article.</p>"
            "<p>Second paragraph.</p>"
        )
        result = strip_lede_dupe(html)
        assert "First paragraph" in result
        assert "Second paragraph" in result

    def test_ignores_short_em(self):
        """Short <em> text (< 20 chars) is ignored — likely inline emphasis."""
        html = (
            "<em>Breaking:</em>"
            "<p>Breaking: Oil prices rose sharply today.</p>"
        )
        result = strip_lede_dupe(html)
        assert result.count("Breaking") == 2  # both kept — em too short


# --- strip_figcaption_paragraph_dupe ---


class TestStripFigcaptionParagraphDupe:
    def test_removes_npr_style_caption_paragraph(self):
        """NPR pattern: <figure>...<figcaption>Caption</figcaption></figure><p>Caption. Credit</p>."""
        html = (
            "<figure><img src='photo.jpg'/>"
            "<figcaption>Mourners carry the casket at the funeral service.</figcaption>"
            "</figure>"
            "<p>Mourners carry the casket at the funeral service. Anna Moneymaker/Getty Images</p>"
            "<p>The ceremony was held on Tuesday morning.</p>"
        )
        result = strip_figcaption_paragraph_dupe(html)
        assert "Mourners carry" in result  # figcaption kept
        assert result.count("Mourners carry") == 1  # duplicate <p> removed
        assert "ceremony was held" in result  # next paragraph preserved

    def test_preserves_non_matching_paragraph(self):
        """Don't strip <p> that doesn't start with figcaption text."""
        html = (
            "<figure><img src='photo.jpg'/>"
            "<figcaption>A scenic view of the mountains.</figcaption>"
            "</figure>"
            "<p>The hikers set out early in the morning for the summit.</p>"
        )
        result = strip_figcaption_paragraph_dupe(html)
        assert "scenic view" in result
        assert "hikers set out" in result

    def test_preserves_short_figcaption(self):
        """Short figcaptions (< 10 chars) are ignored — could be a credit."""
        html = (
            "<figure><img src='photo.jpg'/>"
            "<figcaption>Reuters</figcaption>"
            "</figure>"
            "<p>Reuters reported that the deal was finalized on Monday.</p>"
        )
        result = strip_figcaption_paragraph_dupe(html)
        assert result.count("Reuters") == 2  # both kept — caption too short

    def test_handles_multiple_figures(self):
        """Dedup works across multiple figures in the same article."""
        html = (
            "<figure><figcaption>First image caption text here.</figcaption></figure>"
            "<p>First image caption text here. Photo by John Smith</p>"
            "<p>Article content between images.</p>"
            "<figure><figcaption>Second image shows the building exterior.</figcaption></figure>"
            "<p>Second image shows the building exterior. Jane Doe/AP</p>"
            "<p>The building was completed in 2024.</p>"
        )
        result = strip_figcaption_paragraph_dupe(html)
        assert result.count("First image caption") == 1
        assert result.count("Second image shows") == 1
        assert "Article content between" in result
        assert "building was completed" in result


# --- detect_paywall ---


class TestDetectPaywall:
    def test_nature_style_paywall(self):
        html = "<p>First paragraph.</p><p>Subscribe to read the full article.</p>"
        assert detect_paywall(html) is True

    def test_log_in_to_continue(self):
        html = "<p>Preview text.</p><p>Log in to continue reading.</p>"
        assert detect_paywall(html) is True

    def test_subscribers_only(self):
        html = "<p>This article is for subscribers only.</p>"
        assert detect_paywall(html) is True

    def test_register_for_free(self):
        html = "<p>Some text.</p><p>Register for free to continue.</p>"
        assert detect_paywall(html) is True

    def test_create_free_account(self):
        html = "<p>Some text.</p><p>Create a free account to continue reading.</p>"
        assert detect_paywall(html) is True

    def test_ft_subscribe_to_unlock(self):
        """FT paywall uses 'subscribe to unlock' phrasing."""
        html = (
            "<p>Subscribe to unlock this article</p>"
            "<p>Try unlimited access Only €1 for 4 weeks</p>"
        )
        assert detect_paywall(html) is True

    def test_project_syndicate_truncation(self):
        """Short URL at end indicates truncated article."""
        html = "<p>Article beginning...</p><p>https://prosyn.org/abc123</p>"
        assert detect_paywall(html) is True

    def test_bitly_truncation(self):
        html = "<p>Article beginning...</p><a>https://bit.ly/xyz</a>"
        assert detect_paywall(html) is True

    def test_false_positive_paywall_strategy_article(self):
        """Article ABOUT paywalls should not be flagged."""
        html = (
            "<p>The New York Times has seen great success with its paywall strategy. "
            "Many publishers are now looking at how to subscribe readers to premium content. "
            "The question is whether readers will pay for news.</p>"
        )
        assert detect_paywall(html) is False

    def test_nature_subscription_preview(self):
        html = "<p>Abstract text.</p><p>This is a preview of subscription content, access via your institution.</p>"
        assert detect_paywall(html) is True

    def test_stat_plus_exclusive(self):
        html = "<p>Teaser.</p><p>This article is exclusive to STAT+ subscribers.</p>"
        assert detect_paywall(html) is True

    def test_clean_article(self):
        html = "<p>This is a normal article about technology and science.</p>"
        assert detect_paywall(html) is False


# --- check_quality ---


class TestCheckQuality:
    def test_too_short_article(self):
        html = "<p>" + " ".join(["word"] * 50) + "</p>"
        assert check_quality(html) is True  # rejected

    def test_borderline_short(self):
        html = "<p>" + " ".join(["word"] * 199) + "</p>"
        assert check_quality(html) is True  # rejected

    def test_sufficient_length(self):
        html = "<p>" + " ".join(["word"] * 250) + "</p>"
        assert check_quality(html) is False  # accepted

    def test_exactly_200_words(self):
        html = "<p>" + " ".join(["word"] * 200) + "</p>"
        assert check_quality(html) is False  # accepted

    def test_correction_notice_short(self):
        html = "<p>Correction: The previous version of this article misstated the date.</p>"
        assert check_quality(html) is True  # rejected

    def test_author_correction_short(self):
        html = "<p>Author Correction: A figure was mislabeled in the original publication.</p>"
        assert check_quality(html) is True  # rejected

    def test_correction_notice_250_words_rejected(self):
        """Correction notices between 200 and 399 words are rejected (< 400 threshold)."""
        html = "<p>Correction: The date was wrong.</p><p>" + " ".join(["word"] * 250) + "</p>"
        assert check_quality(html) is True  # rejected

    def test_correction_with_full_article(self):
        """Long correction + full article body (>= 400 words) should pass."""
        html = "<p>Correction: The date was wrong.</p><p>" + " ".join(["word"] * 450) + "</p>"
        assert check_quality(html) is False  # accepted

    def test_ignores_script_and_style_words(self):
        """Words inside <script> and <style> do not count toward MIN_CLEAN_WORDS."""
        js_junk = " ".join(["var"] * 300)
        html = f"<script>{js_junk}</script><style>{js_junk}</style><p>Only ten real words here in this short body.</p>"
        assert check_quality(html) is True  # rejected


# --- Integration: filter ordering ---


class TestFilterOrdering:
    def test_junk_stripped_before_quality_check(self):
        """Junk paragraphs shouldn't count toward word count."""
        # 180 real words + junk paragraph
        real_words = " ".join(["word"] * 180)
        html = f"<p>{real_words}</p><p>Advertisement</p><p>Follow us on Twitter</p>"
        cleaned = strip_junk(html)
        # After stripping, only 180 words remain — should fail quality
        assert check_quality(cleaned) is True

    def test_junk_stripped_paywall_checked(self):
        """Paywall detection works on cleaned content."""
        html = (
            "<p>Some intro text.</p>"
            "<p>Advertisement</p>"
            "<p>Subscribe to read the full article.</p>"
        )
        cleaned = strip_junk(html)
        assert detect_paywall(cleaned) is True


# --- Overhaul regression tests (lxml strip_junk, Build 8 rules, trailing, lede, figcaption, paywall, sanitize) ---


class TestStripJunkOverhaul:
    def test_nested_div_and_wrapper_div(self):
        """lxml traversal strips junk inside wrapper and nested <div>s without dropping wrapper content."""
        html = (
            '<div class="article-body">'
            "<p>Real journalism paragraph.</p>"
            '<div class="promo"><div>Advertisement</div></div>'
            "<div><p>Sign up for our daily newsletter</p></div>"
            "<p>Final paragraph.</p>"
            "</div>"
        )
        result = strip_junk(html)
        assert "Real journalism paragraph." in result
        assert "Final paragraph." in result
        assert "Advertisement" not in result
        assert "Sign up for our daily newsletter" not in result

    def test_decodes_html_entities(self):
        """HTML entities (&#8217;, &rsquo;, &nbsp;) are decoded before matching."""
        html = (
            "<p>Main story text.</p>"
            "<p>We&#8217;d love to hear from you! Email us.</p>"
            "<p>You&nbsp;are&nbsp;now&nbsp;subscribed</p>"
            "<p>You&rsquo;re reading the Up First newsletter. Subscribe here.</p>"
        )
        result = strip_junk(html)
        assert "Main story text." in result
        assert "love to hear" not in result
        assert "subscribed" not in result
        assert "Up First" not in result

    def test_strips_ft_recommended_aside(self):
        html = (
            "<p>FT report text.</p>"
            '<aside class="n-content-recommended"><h3>Recommended</h3><p>Other FT story</p></aside>'
            "<p>More FT report text.</p>"
        )
        result = strip_junk(html)
        assert "FT report text." in result
        assert "More FT report text." in result
        assert "n-content-recommended" not in result
        assert "Other FT story" not in result

    @pytest.mark.parametrize("junk", [
        "Watch: NASA launches Artemis mission to the moon",
        "See also: How electric grids adapt to heatwaves",
        "Related: Inside the semiconductor supply chain",
        "Subscribe to the Daily Tech Podcast on Apple Podcasts and Spotify.",
        "Must be 21+. Gambling problem? Call 1-800-GAMBLER for help.",
        "This article contains affiliate links that may earn a commission.",
        "Bluesky: @reporter.bsky.social",
        "X: @journalist",
        "DOI: 10.1038/d41586-026-00123-4",
        "doi: https://doi.org/10.1038/s41586-025-12345-6",
        "jane.smith@ft.com",
        "Jane Doe is a senior columnist at Foreign Policy covering European security.",
        "John Smith covers ad tech for Marketing Brew.",
        "This post is part of a paid partnership with Brand X.",
        "Eater's editorial team was not involved in the creation of this content.",
        "Explore More Topics",
    ])
    def test_build8_junk_rules_stripped(self, junk):
        html = f"<p>Real content.</p><p>{junk}</p>"
        result = strip_junk(html)
        assert "Real content." in result
        assert junk[:20] not in result

    @pytest.mark.parametrize("safe", [
        "Watch: " + "the committee examined every clause of the proposed bill over four hours of debate, " * 3,
        "More from the central bank report showed that inflation cooled significantly in April.",
        "In your inbox, phishing emails often disguise malicious links as urgent invoices.",
        "Looking for more data on the market? " + ("sign up for " * 30) + "long paragraph without newsletter trigger.",
    ])
    def test_tightened_patterns_preserve_real_prose(self, safe):
        html = f"<p>{safe}</p>"
        result = strip_junk(html)
        assert safe[:25] in result

    def test_strips_inline_em_and_small_preserving_tail(self):
        html = "<p><em>Advertisement</em>Real text right after.</p>"
        result = strip_junk(html)
        assert "Advertisement" not in result
        assert "Real text right after." in result


class TestStripSectionJunkOverhaul:
    def test_handles_h5_and_bold_only_p_headings(self):
        html = (
            "<p>Story body.</p>"
            "<p><strong>Explore More Topics</strong></p>"
            "<ul><li>Climate</li><li>Energy</li></ul>"
        )
        result = strip_section_junk(html)
        assert "Story body." in result
        assert "Explore More Topics" not in result
        assert "Climate" not in result

    def test_handles_h5_junk_heading(self):
        html = (
            "<p>Story body.</p>"
            "<h5>Related content</h5>"
            "<p>Other link 1</p>"
        )
        result = strip_section_junk(html)
        assert "Story body." in result
        assert "Related content" not in result
        assert "Other link 1" not in result


class TestStripTrailingJunkOverhaul:
    def test_strips_multiple_consecutive_trailing_junk_elements(self):
        """Does NOT break on the last match — strips ALL consecutive trailing junk."""
        html = (
            "<p>Final story paragraph.</p>"
            "<p>Reporting by John Smith; editing by Jane Doe</p>"
            "<p>AP Sports: https://apnews.com/sports</p>"
        )
        result = strip_trailing_junk(html)
        assert "Final story paragraph." in result
        assert "Reporting by John Smith" not in result
        assert "AP Sports" not in result

    def test_unwraps_single_article_or_div_wrapper(self):
        html = (
            "<article>"
            "<p>Body paragraph.</p>"
            "<p>Reporting by Jane Doe</p>"
            "<p>Got a tip? tips@example.com</p>"
            "</article>"
        )
        result = strip_trailing_junk(html)
        assert "Body paragraph." in result
        assert "Reporting by Jane Doe" not in result
        assert "Got a tip" not in result

    def test_caps_writing_by_at_200_chars(self):
        long_prose = (
            "Writing by candlelight in the nineteenth century forced novelists to adapt their "
            "daily routines and working habits around seasonal daylight, a practice historians "
            "continue to study across European archives and private letter collections today."
        )
        assert len(long_prose) > 200
        html = f"<p>First paragraph.</p><p>{long_prose}</p>"
        result = strip_trailing_junk(html)
        assert "Writing by candlelight" in result

    def test_correction_removes_only_that_paragraph_not_to_end(self):
        html = (
            "<p>First paragraph.</p>"
            "<p>Correction: An earlier version misstated the year.</p>"
            "<p>Subsequent real paragraph that must remain.</p>"
        )
        result = strip_trailing_junk(html)
        assert "First paragraph." in result
        assert "Correction:" not in result
        assert "Subsequent real paragraph that must remain." in result

    def test_unicode_accented_and_initial_bylines(self):
        html = (
            "<p>Story conclusion.</p>"
            "<p>By Jos\u00e9 Garc\u00eda, J. R. Smith</p>"
        )
        result = strip_trailing_junk(html)
        assert "Story conclusion." in result
        assert "Jos\u00e9" not in result

    def test_leading_byline_not_treated_as_trailing_in_short_article(self):
        html = (
            "<p>By Imran Amed</p>"
            "<p>Real body paragraph one.</p>"
            "<p>Real body paragraph two.</p>"
        )
        result = strip_trailing_junk(html)
        assert "Real body paragraph one." in result
        assert "Real body paragraph two." in result


class TestStripLedeAndFigcaptionOverhaul:
    def test_lede_dupe_checks_em_tail_text(self):
        """<p><em>Lead</em> followed by more text is NOT an em-only lede."""
        html = (
            "<p><em>Oil prices rose on Monday morning</em> after OPEC announced supply cuts.</p>"
            "<p>Oil prices rose on Monday morning in London trading.</p>"
        )
        result = strip_lede_dupe(html)
        assert result.count("Oil prices rose") == 2

    def test_lede_dupe_requires_similarity_ratio(self):
        """Short <em> contained inside a much longer <p> is NOT stripped."""
        html = (
            "<em>Oil prices rose sharply on Monday morning.</em>"
            "<p>Oil prices rose sharply on Monday morning after ministers met in Vienna to "
            "debate production quotas, surprising analysts who had expected output targets "
            "to remain unchanged through the autumn quarter.</p>"
        )
        result = strip_lede_dupe(html)
        assert "ministers met in Vienna" in result

    def test_figcaption_dupe_skips_empty_p_and_normalizes_quotes(self):
        html = (
            "<figure><img src='a.jpg'/>"
            "<figcaption>Biden\u2019s speech at the summit.</figcaption></figure>"
            "<p></p>"
            "<p>Biden's speech at the summit — AP Photo</p>"
            "<p>Real article paragraph.</p>"
        )
        result = strip_figcaption_paragraph_dupe(html)
        assert "AP Photo" not in result
        assert "Real article paragraph." in result


class TestDetectPaywallOverhaul:
    def test_generic_phrase_allowed_in_long_free_article(self):
        """Generic registration phrasing in a >600-word free article is NOT flagged."""
        long_body = "<p>" + " ".join(["journalism"] * 700) + "</p>"
        html = long_body + "<p>Register for free to attend our live reader Q&A next week.</p>"
        assert detect_paywall(html) is False

    def test_strong_paywall_phrase_still_flagged_in_long_text(self):
        long_body = "<p>" + " ".join(["word"] * 700) + "</p>"
        html = long_body + "<p>This article is for subscribers only.</p>"
        assert detect_paywall(html) is True


class TestSanitizeHtml:
    def test_epub_sanitize_allows_code_tables_and_drops_id(self):
        html = (
            '<div class="box" id="bad-id">'
            "<pre><code>x = 1</code></pre>"
            "<p><kbd>Ctrl</kbd> <samp>ok</samp> <del>old</del> <s>strike</s></p>"
            '<table><caption>Data</caption><tfoot><tr><td colspan="2" rowspan="1">Sum</td></tr></tfoot></table>'
            "<script>alert(1)</script>"
            "</div>"
        )
        cleaned = sanitize_html(html)
        assert "<script>" not in cleaned
        assert "bad-id" not in cleaned
        assert 'class="box"' in cleaned
        assert "<pre><code>x = 1</code></pre>" in cleaned
        assert "<kbd>Ctrl</kbd>" in cleaned
        assert "<del>old</del>" in cleaned
        assert "<caption>Data</caption>" in cleaned
        assert "<tfoot>" in cleaned
        assert 'colspan="2"' in cleaned
        assert 'rowspan="1"' in cleaned

    def test_web_sanitize_preserves_paperboy_placeholders_and_strips_trackers(self):
        html = (
            '<p class="lead" id="p1" style="color:red">Hello <a href="https://example.com" title="Ex">link</a></p>'
            '<a href="pb-img:0">bad link</a>'
            '<h1>Should unwrap</h1>'
            '<h2>Keep heading</h2>'
            '<img src="__paperboy_img_0__" alt="Test" title="Caption" class="hero">'
            '<img src="pb-img:1" alt="Second">'
            '<img src="https://tracker.evil.com/pixel.gif" alt="Pixel">'
            '<img src="javascript:alert(1)" alt="XSS">'
            '<table class="t"><tr><th colspan="2">H</th></tr><tr><td rowspan="2">V</td></tr></table>'
            "<script>alert(1)</script>"
        )
        cleaned = sanitize_html_for_web(html)
        assert '<img src="__paperboy_img_0__" alt="Test" title="Caption">' in cleaned
        assert '<img src="pb-img:1" alt="Second">' in cleaned
        assert "tracker.evil.com" not in cleaned
        assert "Pixel" not in cleaned
        assert "javascript:" not in cleaned
        assert "<script>" not in cleaned
        assert "class=" not in cleaned
        assert "id=" not in cleaned
        assert "style=" not in cleaned
        assert "<h1>" not in cleaned
        assert "<h2>Keep heading</h2>" in cleaned
        assert 'rel="noopener noreferrer"' in cleaned
        assert 'href="pb-img:0"' not in cleaned
        assert 'colspan="2"' in cleaned
        assert 'rowspan="2"' in cleaned

    def test_web_sanitize_fallback_without_nh3(self, monkeypatch):
        import builtins

        real_import = builtins.__import__

        def _no_nh3(name, *args, **kwargs):
            if name == "nh3":
                raise ImportError("no nh3")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", _no_nh3)
        html = (
            '<p class="x" style="color:red">Safe</p>'
            '<script>evil()</script>'
            '<img src="__paperboy_img_0__" alt="Test">'
            '<img src="https://tracker.example.com/1x1.gif">'
        )
        cleaned = sanitize_html_for_web(html)
        assert "<script>" not in cleaned
        assert "class=" not in cleaned
        assert "style=" not in cleaned
        assert '__paperboy_img_0__' in cleaned
        assert "tracker.example.com" not in cleaned


class TestDPReviewTrailingCommentWidget:
    def test_strips_about_author_and_loading_comments_section(self):
        html = (
            "<section><p>Photography story body with real reporting.</p></section>"
            "<section><p>About the Author: Jane Doe is a community manager.</p>"
            "<div>View 7 comments</div><div>Forum View</div>"
            "<span>Loading comments…</span></section>"
        )
        cleaned = strip_trailing_junk(html)
        assert "Photography story body" in cleaned
        assert "About the Author" not in cleaned
        assert "Loading comments" not in cleaned

